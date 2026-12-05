// Demo answer-settings (KB04): the admin changes how a knowledge specialist searches and writes (passages per answer, temperature), is refused bad values, sees citations
// locked for the financial specialist, and puts everything back. One seat: admin, on /policies. Storyboard: demos/answer-settings/README.md.
// CURRENT product (ADR 0029): a saved change applies to the NEXT question with no restart, so a take must not run beside an answer take (README, State).
// Writes: two saves on General help (new values, then the originals back). `finally` restores the originals through the API if the take stopped half way.
// The refusals are the console's own checks before anything is sent (features/policies/problem.ts); the server enforces the same bounds.
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 runs everything on the fixture console (no write reaches a stack).
// Live: refuses without DEMO_CONFIRM=1. Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md npx playwright test -c demo/playwright.config.mjs --headed demo/answer-settings.spec.mjs
// UNVERIFIED against the live stack until a take; the fixture screen is the same page.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, typeSlow } from './ui.mjs';
import { logWrite } from './desk-common.mjs';
import { mark } from './kb-lib.mjs';

const ID = 'answer-settings';
const SCOPE = 'general_help';

test(`${ID} answer settings: passages per answer, temperature, refusals, citations locked, restored`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this saves General help retrieval settings on the live stack (and puts them back). Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const { context, page: a } = await kase.open('admin');
  let orig = null, hdr = null;
  const api = (path, init = {}) => context.request.fetch(`${CONSOLE}/api${path}`, { headers: hdr, ...init });
  try {
    const csrf = await signIn(context, 'admin');
    hdr = { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin };
    if (!FIXTURES) {
      const list = (await (await api('/retrieval/settings')).json()).items;
      orig = list.find((i) => i.scope === SCOPE)?.settings;
      if (!orig) throw new Error(`no ${SCOPE} settings on this stack (retrieval settings are not configured)`);
    }
    await a.goto(`${CONSOLE}/policies`);
    await useRole(a, 'admin');
    await expect(a.getByRole('heading', { level: 1, name: 'Policies' })).toBeVisible({ timeout: 30000 });
    await mark(a);
    await a.bringToFront();
    const gh = a.getByRole('region', { name: 'General help' }), pl = a.getByRole('region', { name: 'Products and loans' });
    const topk = gh.getByRole('textbox', { name: /Passages per answer/ }), temp = gh.getByRole('textbox', { name: /^Temperature/ }), topp = gh.getByRole('textbox', { name: /^Top-p/ });
    const save = gh.getByRole('button', { name: 'Save settings for General help' });
    await expect(topk).toBeVisible({ timeout: 30000 });
    const was = { topk: await topk.inputValue(), temp: await temp.inputValue(), topp: await topp.inputValue() };
    const nextK = was.topk === '3' ? '4' : '3';
    const n = narrator(kase, lines, { page: a, seat: 'admin', dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
    const setField = async (loc, text) => { await loc.click(); await loc.press('ControlOrMeta+a'); if (text === '') await loc.press('Backspace'); else await typeSlow(a, text); };
    await n.marker();
    // the whole field (label, box, hint): a box tight to the input cuts its label. pad 2: fields touch, a wider cut-out crosses the next label
    const box = (loc) => loc.locator('xpath=ancestor::div[contains(concat(" ", @class, " "), " field ")][1]');

    await test.step('open', async () => {
      await card(a, { title: 'Tune how answers are written', subtitle: 'A saved change applies to the next question', tag: 'Demo data' }, { n, say: 'cold' });
      await card(a, { title: 'Answer settings', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n, say: 'title' });
    });

    await test.step('1 what can be set', async () => {
      await chapterCard(a, n, { num: 1, title: 'The settings', subtitle: 'One panel for each knowledge specialist' }, { ms: 2400 });
      await n.point('panels', gh, { hold: 2200 });
      await n.point('topk', box(topk), { pad: 2, hold: 2200 });
      await n.point('temp', box(temp), { pad: 2, hold: 2200 });
      await n.point('locked', box(pl.getByText('Always required here', { exact: false })), { pad: 2, hold: 3000 });
    });

    await test.step('2 change two values', async () => {
      await chapterCard(a, n, { num: 2, title: 'Change and save', subtitle: 'General help' }, { ms: 2400 });
      if (was.topp !== '') await setField(topp, ''); // the server takes temperature or top-p, not both: the original top-p is put back in step 4
      await n.show('set-topk', box(topk), () => setField(topk, nextK), { pad: 2, actAt: 1200, hold: 800 });
      await n.show('set-temp', box(temp), () => setField(temp, '0.3'), { pad: 2, actAt: 1200, hold: 800 });
      logWrite(kase.dir, `save General help: top-k ${nextK}, temperature 0.3 (originals ${JSON.stringify(was)})`);
      await n.show('save', save, () => save.click(), { actAt: 1000, hold: 800 });
      const saved = a.getByText('General help settings saved.');
      await expect(saved, 'the save is confirmed').toBeVisible({ timeout: 15000 });
      await kase.shot(a, '01-saved');
      await n.say('saved'); // no spotlight: the toast leaves before the line ends
    });

    await test.step('3 bad values are refused', async () => {
      await chapterCard(a, n, { num: 3, title: 'Bad values', subtitle: 'Refused with a reason' }, { ms: 2400 });
      const alert = gh.getByRole('alert');
      await n.show('bad-topk', box(topk), () => setField(topk, '9'), { pad: 2, actAt: 1000, hold: 600 });
      await save.click();
      await expect(alert).toContainText('whole number from 1 to 6');
      await n.point('bad-topk-says', alert, { pad: 2, hold: 2500 });
      await setField(topk, nextK);
      await n.show('bad-both', box(topp), () => setField(topp, '0.9'), { pad: 2, actAt: 1000, hold: 600 });
      await save.click();
      await expect(alert).toContainText('temperature or top-p, not both');
      await kase.shot(a, '02-refused');
      await n.point('bad-both-says', alert, { pad: 2, hold: 2800 });
      await setField(topp, '');
    });

    await test.step('4 put it back', async () => {
      await chapterCard(a, n, { num: 4, title: 'Restore', subtitle: 'The originals, saved again' }, { ms: 2400 });
      await n.show('restore-topk', box(topk), () => setField(topk, was.topk), { pad: 2, actAt: 1000, hold: 600 });
      await n.show('restore-temp', box(temp), () => setField(temp, was.temp), { pad: 2, actAt: 1000, hold: 600 });
      if (was.topp !== '') await setField(topp, was.topp);
      logWrite(kase.dir, 'save General help: the originals back');
      const again = await n.say('restore-save', { wait: false }); // the save and the reload are on screen
      await save.click();
      await expect(a.getByText('General help settings saved.').last()).toBeVisible({ timeout: 15000 });
      await a.reload();
      if (FIXTURES) await useRole(a, 'admin'); // the fixture user lives in memory: a reload drops it (and the fixture's saved values)
      await expect(topk).toHaveValue(was.topk, { timeout: 30000 });
      await expect(temp).toHaveValue(was.temp);
      await expect(topp).toHaveValue(was.topp);
      await again.done();
      await n.point('restored', gh, { hold: 2800 });
      await pause(a, 500);
      await card(a, { title: 'Answer settings', subtitle: 'What this does not show: the answers these settings shape, or switching citations off for General help.', tag: 'Demo data' }, { n, say: ['limits', 'next'], keep: true });
    });
    if (orig) { // the stack agrees the originals are back
      const now = (await (await api('/retrieval/settings')).json()).items.find((i) => i.scope === SCOPE).settings;
      expect(now, 'the stack holds the original settings again').toEqual(orig);
    }
  } finally {
    try {
      if (orig && hdr) {
        const now = (await (await api('/retrieval/settings')).json()).items.find((i) => i.scope === SCOPE)?.settings;
        if (JSON.stringify(now) !== JSON.stringify(orig)) {
          logWrite(kase.dir, 'restore General help through the API (the take stopped early)');
          await api(`/retrieval/settings/${SCOPE}`, { method: 'PUT', data: { top_k: orig.top_k, temperature: orig.temperature, top_p: orig.top_p, citation_required: orig.citation_required } });
        }
      }
    } finally { writeCueLog(kase.dir, log); }
  }
});
