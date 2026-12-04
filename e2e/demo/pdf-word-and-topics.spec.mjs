// Demo pdf-word-and-topics (KB02): an admin uploads a PDF, a Word file and a text file as drafts, each with the topics that decide which lines may find it;
// a customer then asks the same question on two lines and gets an answer on one only. Two seats, one video each, in this order: admin, customer.
// Storyboard: demos/pdf-word-and-topics/README.md. CURRENT product (ADR 0111 topics, ADR 0073 drafts): uploads wait as drafts; topics are ticked at upload.
// LEAVES NOTHING: every upload stays a draft (no approve, so nothing is searchable) and is deleted again (one on camera, the rest in `finally`).
// The topic effect is shown with a document the stack already has: the Saturday-hours guide (topic Service, approved for Everyone) is answered on
// "Branch hours and fees" and not found on "Loans and rates", which searches only lending, mortgages, savings and cards (the Documents page says so).
// The files are built in the spec (e2e/demo/kb-files.mjs): a PDF, a .docx and a .txt, no binary in the repo.
// Live only (the customer page has no fixture). Refuses without DEMO_CONFIRM=1: it writes three drafts and spends two chat answers.
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md npx playwright test -c demo/playwright.config.mjs --headed demo/pdf-word-and-topics.spec.mjs
// Mux: seats admin, customer (README). UNVERIFIED until a live take.
import { test, expect, signIn, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, clearPointer, typeSlow } from './ui.mjs';
import { logWrite } from './desk-common.mjs';
import { BLUR_IDS, mark, adminApi, docRow, customerSeat, makePdf, makeDocx } from './kb-lib.mjs';

const ID = 'pdf-word-and-topics';
const WORDS = ['amber', 'birch', 'cedar', 'delta', 'ember', 'fern', 'garnet', 'hazel', 'iris', 'juniper', 'kestrel', 'linden', 'maple'];
const HOURS = { id: 'guide-opening-hours-contact', q: 'When is a branch open on Saturday?', a: /(?<!\d)9(?!\d)|\bnine\b/i };
const cap = (w) => w[0].toUpperCase() + w.slice(1);

test(`${ID} PDF, Word and text uploads, and the topics that limit which lines find them`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: live only. The customer page has no fixture that serves lines.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this uploads three drafts (deleted again) and spends two chat answers. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const adm = await kase.open('admin', { initScript: BLUR_IDS });
  const a = adm.page;
  const made = []; // ids this take uploaded, deleted in finally if still drafts
  let kb = null;
  try {
    const csrf = await signIn(adm.context, 'admin');
    kb = adminApi(adm.context, csrf);
    const all = await kb.docs();
    // off camera, before any write: the seeded document the customer part needs, and no draft left from an earlier take
    const hours = all.find((d) => d.id === HOURS.id);
    if (!hours || hours.status !== 'approved' || hours.audience !== 'public') throw new Error(`refused before any write: ${HOURS.id} must be approved for Everyone (everyday-requests README, Prerequisites). Nothing was changed.`);
    if (hours.tags.some((t) => ['lending', 'mortgages', 'savings', 'cards'].includes(t))) throw new Error(`refused before any write: ${HOURS.id} carries a lending topic, so the Loans and rates line would find it. Nothing was changed.`);
    const left = all.find((d) => d.status === 'draft' && /^(rate-sheet|mortgage-note|branch-note)-/.test(d.id));
    if (left) throw new Error(`refused before any write: a draft ${left.id} is left from an earlier take. Delete it on its Documents page. Nothing was changed.`);
    const word = WORDS.find((w) => !all.some((d) => d.id.endsWith(`-${w}`) && /^(rate-sheet|mortgage-note|branch-note)-/.test(d.id)));
    if (!word) throw new Error('refused: every name word is used. Add words to WORDS in this spec.');
    const files = [
      { key: 'pdf', id: `rate-sheet-${word}`, ext: 'pdf', mime: 'application/pdf', topic: 'Lending', topicKey: 'lending',
        buf: makePdf(`Savings rate sheet, ${cap(word)} edition`, ['The savings account pays a variable rate. The rate can change when the base rate changes.', 'Interest is paid into the account every month.']) },
      { key: 'docx', id: `mortgage-note-${word}`, ext: 'docx', mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', topic: 'Mortgages', topicKey: 'mortgages',
        buf: makeDocx(`Mortgage overpayment note, ${cap(word)} edition`, ['You may repay part of a mortgage early, up to a yearly limit, without a fee.', 'Tell us when you pay, so that the balance is updated the same day.']) },
      { key: 'txt', id: `branch-note-${word}`, ext: 'txt', mime: 'text/plain', topic: null, topicKey: null,
        buf: Buffer.from(`Branch parking note, ${cap(word)} edition\n\nBranch car parks are free for the first hour. Ask at the desk for a longer stay.\n`) },
    ];
    console.log(`this take's documents: ${files.map((f) => `${f.id}.${f.ext}`).join(', ')}`);

    await a.goto(`${CONSOLE}/knowledge/documents`);
    await expect(a.getByText(/^\d+ documents?$/)).toBeVisible({ timeout: 30000 });
    await mark(a);
    await a.bringToFront();
    const na = narrator(kase, lines, { page: a, seat: 'admin', dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
    await na.marker();

    await test.step('open', async () => {
      await card(a, { title: 'Any office file, the right topics', subtitle: 'A topic decides which line may find a document', tag: 'Demo data' }, { n: na, say: 'cold' });
      await card(a, { title: 'PDF, Word and text uploads', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: na, say: 'title' });
    });

    await test.step('1 three file types, three drafts', async () => {
      await chapterCard(a, na, { num: 1, title: 'Upload three files', subtitle: 'The admin\'s screen' }, { ms: 2400 });
      await na.point('hint', a.locator('.hint', { hasText: 'PDF, Word, Markdown or text' }), { hold: 2200 });
      for (const f of files) {
        const file = a.getByLabel('File', { exact: true });
        await na.show(`pick-${f.key}`, file, () => file.setInputFiles({ name: `${f.id}.${f.ext}`, mimeType: f.mime, buffer: f.buf }), { actAt: 1800, hold: 1200 });
        if (f.topic) {
          const box = a.getByLabel(f.topic, { exact: true });
          await na.show(`topic-${f.key}`, box.locator('xpath=ancestor::label[1]'), () => box.check(), { actAt: 1500, hold: 1200 });
          await expect(box).toBeChecked();
        } else await na.point(`topic-${f.key}`, a.getByRole('group', { name: /^Topics/ }), { hold: 1500 });
        logWrite(kase.dir, `upload ${f.id}.${f.ext} as a draft${f.topic ? `, topic ${f.topic}` : ''}`);
        made.push(f.id);
        await a.getByRole('button', { name: 'Upload as draft' }).click();
        await expect(a.getByText(`${f.id} is waiting for approval.`, { exact: false }), `${f.id} is stored as a draft`).toBeVisible({ timeout: 30000 });
        await pause(a, 800);
      }
      await kase.shot(a, '01-three-drafts');
    });

    await test.step('2 the list shows type, status and topics', async () => {
      await chapterCard(a, na, { num: 2, title: 'The list', subtitle: 'Status and topics at a glance' }, { ms: 2400 });
      const stored = await kb.docs();
      for (const f of files) {
        const d = stored.find((x) => x.id === f.id);
        expect(d?.status, `${f.id} is a draft`).toBe('draft');
        expect(d.tags, `${f.id} carries ${f.topicKey ?? 'no topic'}`).toEqual(f.topicKey ? [f.topicKey] : []);
        expect(d.chars, `${f.id} was parsed (it has text)`).toBeGreaterThan(40);
      }
      const row = docRow(a, files[0].id);
      await expect(row.getByText('Draft', { exact: true })).toBeVisible({ timeout: 30000 });
      await na.point('list-drafts', row.getByText('Draft', { exact: true }), { hold: 2000 });
      await na.point('list-topics', row.getByText(files[0].topic, { exact: true }), { hold: 2200 });
    });

    await test.step('3 read one and delete the drafts', async () => {
      await chapterCard(a, na, { num: 3, title: 'Read one', subtitle: 'What the parser kept' }, { ms: 2400 });
      const w = files[1];
      await na.show('open-word', docRow(a, w.id).getByRole('cell', { name: w.id, exact: true }), async () => { await clearPointer(a); await docRow(a, w.id).getByRole('cell', { name: w.id, exact: true }).click(); }, { actAt: 900, hold: 1000 });
      await expect(a.getByRole('heading', { name: w.id })).toBeVisible({ timeout: 30000 });
      await na.point('facts', a.getByText('Sections', { exact: true }), { hold: 2200 });
      await na.point('preview', a.getByText('The first part of the text', { exact: false }), { hold: 2500 });
      await kase.shot(a, '02-detail');
      const reject = a.getByRole('button', { name: 'Reject', exact: true });
      logWrite(kase.dir, `reject (delete) draft ${w.id}`);
      await na.show('reject', reject, () => reject.click(), { actAt: 800, hold: 1000 });
      const dialog = a.getByRole('dialog', { name: 'Reject and delete this draft?' });
      await dialog.getByLabel(/^Type .+ to confirm$/).click();
      await typeSlow(a, w.id); // the dialog keeps Delete draft disabled until the name is typed
      await dialog.getByRole('button', { name: 'Delete draft' }).click();
      await expect(a.getByText('Rejected. The draft is deleted.'), 'the draft is deleted').toBeVisible({ timeout: 30000 });
      made.splice(made.indexOf(w.id), 1);
      await na.point('deleted', a.getByText('Rejected. The draft is deleted.'), { hold: 2000 });
    });

    // the second seat: nothing above is approved, so this uses the seeded guide; the customer needs no sign-in
    await test.step('4 the same question on two lines', async () => {
      const c = await customerSeat(kase, lines, log, 'customer');
      await c.page.bringToFront();
      await c.n.marker();
      await c.chapter({ num: 4, title: 'Topics at work', subtitle: 'The customer\'s screen. A guide that already has its topic.' });
      await c.pickLine('line-loans', 'Loans and rates');
      const none = await c.ask('ask-loans', HOURS.q, HOURS.a);
      expect(none.seen, 'the Loans and rates line does not find the hours guide').toBe('none');
      await c.n.point('loans-none', none.reply, { hold: 2500 });
      await c.n.show('next-chat', c.chat.locator('header').getByRole('button', { name: 'End chat', exact: true }), async () => { await c.end(); await c.newChat(); }, { actAt: 900, hold: 1200 });
      await c.pickLine('line-hours', 'Branch hours and fees');
      const found = await c.ask('ask-hours', HOURS.q, HOURS.a);
      expect(found.seen, 'the Branch hours and fees line answers with the Saturday hours').toBe('answered');
      await kase.shot(c.page, '03-hours');
      await c.n.point('hours-answer', found.reply, { hold: 2800 });
      await c.end();
      const end = { title: 'PDF, Word and text uploads', subtitle: 'What this does not show: approving a document, or a document with no topic on the Loans line.', tag: 'Demo data' };
      await card(c.page, end, { n: c.n, say: ['limits', 'next'], keep: true });
    });
  } finally {
    try {
      if (kb) for (const id of made) { const d = (await kb.docs().catch(() => [])).find((x) => x.id === id); if (d?.status === 'draft') { logWrite(kase.dir, `delete draft ${id}`); await kb.remove(id).catch(() => {}); } }
    } finally { writeCueLog(kase.dir, log); }
  }
});
