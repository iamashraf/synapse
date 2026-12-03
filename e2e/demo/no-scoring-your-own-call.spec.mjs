// Demo no-scoring-your-own-call: narrated, one seat (demo-sup-1). Quality, filter All, a call this supervisor handled (took over), its review page:
// the score panel is read only ("Read only", "You handled this call, so someone else must score it"), no radios, no Save score. Storyboard: demos/no-scoring-your-own-call/README.md.
// Read only: GET /api/reviews and /api/reviews/<id>; opening a review is audited. Scores nothing, so it consumes no call.
// Needs one ended call the supervisor handled: the review's can_score_reason is "own_call". transfer-and-coach leaves one (the take-over); DEMO_CALL_ID names one.
// Live: refuses without DEMO_CONFIRM=1 and when no such call exists. Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (the fixture console's own-call row).
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { getJson } from './sv-lib.mjs';
import { COVER, MASK_IDS } from './cx-voice.mjs';

const ID = 'no-scoring-your-own-call';
const MAX_LOOKED = 25; // reviews read one by one to find an own call
// the Quality list's order (QualityListScreen order()): flagged first, then the newest ended
const listIndex = (rows, cid) => [...rows].sort((a, b) => Number(b.verdict === 'flagged') - Number(a.verdict === 'flagged') || Date.parse(b.ended_at) - Date.parse(a.ended_at)).findIndex((r) => r.call_id === cid);

test(`${ID} no scoring your own call: the score panel is read only`, async ({ kase }) => {
  test.setTimeout(5 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this signs in to the live console as a supervisor. Set DEMO_CONFIRM=1.');
  const { context, page: s } = await kase.open('supervisor', { initScript: FIXTURES ? '' : COVER + MASK_IDS });
  s.setDefaultTimeout(30000);
  const n = narrator(kase, loadLines(ID), { page: s, dir: kase.dir, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  const main = s.locator('main');
  try {
    await signIn(context, 'supervisor');
    let rows = [], own = process.env.DEMO_CALL_ID ?? null;
    if (!FIXTURES) {
      rows = (await getJson(context, CONSOLE, '/api/reviews?state=all')).reviews;
      if (!own) {
        for (const r of rows.slice(0, MAX_LOOKED)) {
          const d = await getJson(context, CONSOLE, `/api/reviews/${r.call_id}`).catch(() => null);
          if (d?.can_score_reason === 'own_call') { own = r.call_id; break; }
        }
      }
      if (!own) throw new Error('refused: no ended call that demo-sup-1 handled. Take one over first (transfer-and-coach), or set DEMO_CALL_ID. Nothing was changed.');
      const d = await getJson(context, CONSOLE, `/api/reviews/${own}`);
      if (d.can_score_reason !== 'own_call') throw new Error('refused: DEMO_CALL_ID is not a call this supervisor handled. Nothing was changed.');
    }
    await s.goto(`${CONSOLE}/wall`);
    await useRole(s, 'supervisor');
    await expect(s.getByRole('heading', { name: 'Floor', level: 1 })).toBeVisible({ timeout: 30000 });
    await s.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    await demoTag(s);
    await n.marker();

    await test.step('open', async () => {
      await card(s, { title: 'No scoring your own call', subtitle: 'Synapse Bank and its staff are fictional.', tag: 'Demo data' }, { n, say: ['cold-1', 'title'] });
    });

    await test.step('1 quality, all calls, the own call', async () => {
      const link = s.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Quality', exact: true });
      await n.show('nav', link, async () => { await clearPointer(s); await link.click(); }, { actAt: 1200, hold: 1000 });
      await expect(s.getByRole('heading', { name: 'Quality' })).toBeVisible();
      const all = s.getByRole('group', { name: 'Show calls' }).getByRole('button', { name: 'All' });
      await n.show('list', all, async () => { await clearPointer(s); await all.click(); }, { actAt: 1200, hold: 1200 });
      await expect(all).toHaveAttribute('aria-pressed', 'true');
      const table = s.getByRole('table', { name: 'Calls to review' });
      await expect(table.locator('tbody tr').first()).toBeVisible({ timeout: 30000 });
      const row = FIXTURES ? table.locator('tbody tr').first() : table.locator('tbody tr').nth(listIndex(rows, own));
      await n.show('row', row, async () => { await clearPointer(s); await row.click(); }, { actAt: 2200, hold: 800, pad: 2 });
      await expect(s).toHaveURL(/\/quality\/[0-9a-z]+$/);
      const panel = s.locator('.panel').filter({ has: s.getByRole('heading', { name: 'Score', exact: true }) });
      await expect(panel.getByText('Read only', { exact: true })).toBeVisible();
      await kase.shot(s, '01-read-only');
      await n.point('readonly', panel, { hold: 1800 });
      const why = main.getByText('You handled this call, so someone else must score it');
      await expect(why).toBeVisible();
      await n.point('reason', why, { hold: 2200 });
      await expect(main.getByRole('radio'), 'no score radios').toHaveCount(0);
      await expect(main.getByRole('button', { name: 'Save score' }), 'no Save score').toHaveCount(0);
      await n.point('noform', panel, { hold: 1800 });
      await card(s, { title: 'No scoring your own call', subtitle: 'Someone else scores it. Try it: GUIDE.md', tag: 'Demo data' }, { n, say: ['close'], keep: true });
      await pause(s, 800);
    });
  } finally {
    n.write();
  }
});
