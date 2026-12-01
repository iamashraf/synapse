// Demo withdraw-and-replace (KB03): a new edition replaces an approved document in one step, and a withdrawn document is gone for good.
// Four seats, one video each, in this order: admin (edition two uploaded and approved as a replacement; edition one reads Withdrawn and "Replaced by"),
// customer (asks: the answer names the new branch and cites edition two), closer (the admin again: Withdraw edition two), customer2 (the same question: not in my sources).
// Storyboard: demos/withdraw-and-replace/README.md. CURRENT product (ADR 0112 editions, ADR 0078 withdraw): approving with "Replaces" withdraws the old one in the same step.
// PERMANENT: both documents end Withdrawn and a withdrawn name is never reused, so each take picks the next free pair safe-deposit-<word>-first / -second.
// Edition one is uploaded and approved OFF CAMERA through the console API before the first marker (it is the starting state of the story).
// Refuses before any write when an approved document about safe deposit boxes exists (an earlier take's would answer the question) or a draft of this series is left.
// `finally` deletes this take's drafts and never withdraws anything. Live writes: two uploads, three approvals and withdrawals (permanent), two chat answers.
// Live only: the customer page has no fixture. Refuses without DEMO_CONFIRM=1. Rehearse without DEMO_PERMANENT=1: it stops after edition two is a draft (and deletes both).
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_PERMANENT=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md npx playwright test -c demo/playwright.config.mjs --headed demo/withdraw-and-replace.spec.mjs
// Mux: seats admin, customer, closer, customer2 (README). UNVERIFIED until a live take.
import { test, expect, signIn, pickOption, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { clearPointer, typeSlow } from './ui.mjs';
import { logWrite } from './desk-common.mjs';
import { BLUR_IDS, mark, adminApi, docRow, customerSeat } from './kb-lib.mjs';

const ID = 'withdraw-and-replace';
const WORDS = ['amber', 'birch', 'cedar', 'delta', 'ember', 'fern', 'garnet', 'hazel', 'iris', 'juniper', 'kestrel', 'linden', 'maple', 'nutmeg', 'olive', 'pine'];
const QUESTION = 'Which branch has safe deposit boxes?';
const PERMANENT = process.env.DEMO_PERMANENT === '1';
const cap = (w) => w[0].toUpperCase() + w.slice(1);
// no digits in the body: the preview hides numbers, and the chat shows a number as withheld
const body = (title, branch) => `# ${title}

## Where

Safe deposit boxes are kept at the ${branch} branch. No other branch has them.

## How to ask

Ask at the desk of the ${branch} branch. A box is shown to you before you sign for it.
`;

test(`${ID} withdraw and replace: a new edition retires the old one, a withdrawn document is gone`, async ({ kase }) => {
  test.setTimeout(25 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: live only. The customer page has no fixture that serves Sources.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this approves and withdraws documents for good and spends two chat answers. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };
  const adm = await kase.open('admin', { initScript: BLUR_IDS });
  const a = adm.page;
  let kb = null, one = '', two = '';
  const keepGoing = () => PERMANENT;
  const say = (page, seat) => narrator(kase, lines, { page, seat, ...opts });
  const up = (name, text) => kb.api('/documents', { method: 'POST',
    data: { filename: `${name}.md`, content_b64: Buffer.from(text).toString('base64'), audience: 'public', tags: [] } });
  const status = async (id) => (await kb.docs()).find((d) => d.id === id)?.status;
  const dialogFor = (p, title) => p.getByRole('dialog', { name: title });
  // the typed name, then the confirm button; the pointer is released before the click (the dialog closes on it)
  const typeAndConfirm = async (n, p, dialog, name, confirmName, lineId) => {
    const box = dialog.getByLabel(/^Type .+ to confirm$/), yes = dialog.getByRole('button', { name: confirmName, exact: true });
    await n.show(lineId, box, async () => { await box.click(); await typeSlow(p, name); await clearPointer(p); await yes.click(); }, { actAt: 1500, hold: 800 });
  };
  try {
    const csrf = await signIn(adm.context, 'admin');
    kb = adminApi(adm.context, csrf);
    const all = await kb.docs();
    const other = all.find((d) => d.status === 'approved' && /safe deposit/i.test(d.title));
    if (other) throw new Error(`refused before any write: ${other.id} ("${other.title}") is approved and would answer the question. Nothing was changed.`);
    const left = all.find((d) => d.status === 'draft' && d.id.startsWith('safe-deposit-'));
    if (left) throw new Error(`refused before any write: a draft ${left.id} is left from an earlier take. Delete it on its Documents page. Nothing was changed.`);
    const word = WORDS.find((w) => !all.some((d) => d.id.startsWith(`safe-deposit-${w}-`)));
    if (!word) throw new Error('refused: every name word is used. Add words to WORDS in this spec.');
    one = `safe-deposit-${word}-first`; two = `safe-deposit-${word}-second`;
    const T1 = `Safe deposit boxes, ${cap(word)}, first edition`, T2 = `Safe deposit boxes, ${cap(word)}, second edition`;
    console.log(`this take's documents: ${one}, ${two}`);

    // off camera: edition one, uploaded and approved (the story starts with it live)
    const upOne = await up(one, body(T1, 'Harbour'));
    expect(upOne.status(), `edition one uploaded: ${(await upOne.text()).slice(0, 200)}`).toBe(200);
    logWrite(kase.dir, `upload ${one}.md, audience Everyone (off camera)`);
    if (!keepGoing()) { console.log('rehearsal: edition one stays a draft (DEMO_PERMANENT=1 approves for good)'); }
    else {
      const ok = await kb.api(`/documents/${one}/approve`, { method: 'POST', data: { confirm: true, confirm_id: one } });
      expect(ok.status(), 'edition one approved').toBe(200);
      logWrite(kase.dir, `approve ${one} (off camera, permanent)`);
    }

    await a.goto(`${CONSOLE}/knowledge/documents`);
    await expect(a.getByText(/^\d+ documents?$/)).toBeVisible({ timeout: 30000 });
    await mark(a);
    await a.bringToFront();
    const na = say(a, 'admin');
    await na.marker();
    await test.step('open', async () => {
      await card(a, { title: 'Out with the old edition', subtitle: 'A new edition replaces it. Withdrawn is for good.', tag: 'Demo data' }, { n: na, say: 'cold' });
      await card(a, { title: 'Withdraw and replace', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: na, say: 'title' });
    });

    await test.step('1 upload the new edition', async () => {
      await chapterCard(a, na, { num: 1, title: 'A new edition', subtitle: 'The admin\'s screen' }, { ms: 2400 });
      if (keepGoing()) await na.point('one-live', docRow(a, one).getByText('Approved', { exact: true }), { hold: 2200 });
      const file = a.getByLabel('File', { exact: true });
      await na.show('pick-file', file, () => file.setInputFiles({ name: `${two}.md`, mimeType: 'text/markdown', buffer: Buffer.from(body(T2, 'Riverside')) }), { actAt: 2000, hold: 1200 });
      const everyone = a.getByRole('group', { name: 'Who may hear it' }).getByRole('button', { name: 'Everyone' });
      await na.show('audience', everyone, () => everyone.click(), { actAt: 1500, hold: 1000 });
      logWrite(kase.dir, `upload ${two}.md as a draft, audience Everyone`);
      const send = a.getByRole('button', { name: 'Upload as draft' });
      await na.show('upload', send, () => send.click(), { actAt: 1200, hold: 1000 });
      await expect(a.getByText(`${two} is waiting for approval.`, { exact: false })).toBeVisible({ timeout: 30000 });
      expect(await status(two), 'edition two is a draft').toBe('draft');
    });

    await test.step('2 approve it as a replacement', async () => {
      await chapterCard(a, na, { num: 2, title: 'Replaces', subtitle: 'One step: approve the new, withdraw the old' }, { ms: 2400 });
      const row = docRow(a, two);
      await na.show('open-draft', row.getByRole('cell', { name: two, exact: true }), async () => { await clearPointer(a); await row.getByRole('cell', { name: two, exact: true }).click(); }, { actAt: 900, hold: 1000 });
      await expect(a.getByRole('heading', { name: two })).toBeVisible({ timeout: 30000 });
      const approve = a.getByRole('button', { name: 'Approve', exact: true });
      await na.show('approve', approve, () => approve.click(), { actAt: 1500, hold: 800 });
      const dialog = dialogFor(a, 'Approve this document?');
      if (!keepGoing()) { // rehearsal: nothing is approved, so there is no old edition to replace
        await na.show('type-name', dialog.getByLabel(/^Type .+ to confirm$/), async () => {}, { actAt: 500, hold: 500 });
        await clearPointer(a); await a.keyboard.press('Escape');
        console.log('rehearsal: stopped before the approve (DEMO_PERMANENT=1 for the real take)');
        return;
      }
      const pick = dialog.getByLabel('Replaces (optional)');
      await na.show('replaces', pick, () => pickOption(a, pick, one, { dwell: 900 }), { actAt: 900, hold: 800 });
      await expect(dialog.getByText(new RegExp(`${one} is withdrawn for good`)), 'the dialog says the old edition is withdrawn for good').toBeVisible();
      await na.point('consequence', dialog.getByText(new RegExp(`${one} is withdrawn for good`)), { hold: 2500 });
      logWrite(kase.dir, `approve ${two} replacing ${one} (permanent: ${one} is withdrawn)`);
      await typeAndConfirm(na, a, dialog, two, 'Approve and withdraw the old one', 'type-name');
      const done = a.getByText(`Approved. ${one} is withdrawn and the knowledge agent now finds this edition.`);
      await expect(done, 'the edition approves at once').toBeVisible({ timeout: 10000 });
      expect(await status(two), 'edition two is approved').toBe('approved');
      expect(await status(one), 'edition one is withdrawn').toBe('withdrawn');
      await kase.shot(a, '01-edition');
      await na.point('done', done, { hold: 2500 });
    });

    if (!keepGoing()) return;
    await test.step('3 the old edition reads Withdrawn', async () => {
      await chapterCard(a, na, { num: 3, title: 'The old edition', subtitle: 'Still on record, no longer searched' }, { ms: 2400 });
      await a.goto(`${CONSOLE}/knowledge/documents/${one}`);
      await expect(a.getByRole('heading', { name: one })).toBeVisible({ timeout: 30000 });
      await na.point('old-status', a.getByText('The agent cannot find this document. It was withdrawn.', { exact: false }), { hold: 2500 });
      await na.point('old-replaced', a.getByText('Replaced by', { exact: true }), { hold: 2500 });
      await kase.shot(a, '02-withdrawn');
    });

    await test.step('4 the customer asks', async () => {
      const c = await customerSeat(kase, lines, log, 'customer');
      await c.page.bringToFront();
      await c.n.marker();
      await c.chapter({ num: 4, title: 'The customer asks', subtitle: 'Only the new edition can answer' });
      await c.pickLine('line-hours', 'Branch hours and fees');
      const r = await c.ask('ask-box', QUESTION);
      expect(r.seen, 'the answer lists Sources').toBe('sourced');
      expect(r.text, 'the answer names the new branch').toMatch(/Riverside/);
      expect(r.text, 'the answer does not name the old branch').not.toMatch(/Harbour/);
      await kase.shot(c.page, '03-answer');
      await c.n.point('box-reply', r.reply, { hold: 2500 });
      await c.n.point('box-sources', r.sources, { hold: 2500 });
      await c.end();
    });

    await test.step('5 withdraw the new edition', async () => {
      const cl = await kase.open('closer', { initScript: BLUR_IDS });
      await signIn(cl.context, 'admin');
      const p = cl.page;
      await p.goto(`${CONSOLE}/knowledge/documents/${two}`);
      await expect(p.getByRole('heading', { name: two })).toBeVisible({ timeout: 30000 });
      await mark(p);
      await p.bringToFront();
      const n = say(p, 'closer');
      await n.marker();
      await chapterCard(p, n, { num: 5, title: 'Withdraw', subtitle: 'The admin\'s screen again' }, { ms: 2400 });
      const w = p.getByRole('button', { name: 'Withdraw', exact: true });
      await n.show('withdraw', w, () => w.click(), { actAt: 1500, hold: 800 });
      const dialog = dialogFor(p, 'Withdraw this document?');
      await n.point('forever', dialog.getByText('This cannot be undone here', { exact: false }), { hold: 3000 });
      logWrite(kase.dir, `withdraw ${two} (permanent)`);
      await typeAndConfirm(n, p, dialog, two, 'Withdraw document', 'w-type');
      const done = p.getByText('Withdrawn. The knowledge agent can no longer find it.');
      await expect(done, 'the withdraw answers').toBeVisible({ timeout: 10000 });
      expect(await status(two), 'edition two is withdrawn').toBe('withdrawn');
      await kase.shot(p, '04-withdrawn');
      await n.point('w-done', done, { hold: 2500 });
    });

    await test.step('6 the same question', async () => {
      const c = await customerSeat(kase, lines, log, 'customer2');
      await c.page.bringToFront();
      await c.n.marker();
      await c.chapter({ num: 6, title: 'Asked again', subtitle: 'The customer\'s screen' });
      await c.pickLine('line-hours2', 'Branch hours and fees');
      const r = await c.ask('ask-again', QUESTION);
      expect(r.seen, 'nothing is found').toBe('none');
      await kase.shot(c.page, '05-none');
      await c.n.point('none', r.nosrc, { hold: 2800 });
      await c.end();
      await card(c.page, { title: 'Withdraw and replace', subtitle: 'A new edition retires the old one. A withdrawn document stays withdrawn.', tag: 'Demo data' }, { n: c.n, say: ['limits', 'next'], keep: true });
    });
  } finally {
    try { // a rehearsal or a stopped take leaves no draft behind; an approved or withdrawn document is never touched here (README, State)
      if (kb) for (const id of [one, two].filter(Boolean)) { if (await status(id).catch(() => null) === 'draft') { logWrite(kase.dir, `delete draft ${id}`); await kb.remove(id).catch(() => {}); } }
    } finally { writeCueLog(kase.dir, log); }
  }
});
