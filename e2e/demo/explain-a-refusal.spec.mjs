// Demo explain-a-refusal: narrated, one on-camera seat (`console`, supervisor).
// Live side effects: one unverified chat and its model calls (cents); the guard also asks for a person, so no desk agent should be Ready; audit rows for the views.
// Refuses without DEMO_CONFIRM=1 and under DEMO_FIXTURES. Clips first: scripts/demo_narration.sh explain-a-refusal
import { test, expect, signIn, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';
import { MASK_IDS, together } from './cx-voice.mjs';
import { strangerChat } from './obs-lib.mjs';

const ID = 'explain-a-refusal';
const MASK_LONG_IDS = MASK_IDS.replace('[0-9a-f]{8,}', '[0-9a-f]{20,}');

const retryAlert = (s, check) => expect(async () => {
  const again = s.getByRole('button', { name: 'Try again' });
  if (await again.isVisible()) await again.click();
  await check();
}).toPass({ timeout: 120000, intervals: [1000] });

test(`${ID} why the agent said no: the refusal, its reason and rule, its prompt, the audit record`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: the call, the drawer and the audit rows are live only; this demo has no fixture path.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a chat on the live stack and spends model calls. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };

  try {
    const con = await kase.open('console', { initScript: MASK_LONG_IDS });
    const s = con.page;
    s.setDefaultTimeout(30000);
    await signIn(con.context, 'supervisor');
    const api = (path) => getJson(con.context, CONSOLE, path);
    const me = (await api('/api/me')).user.name;
    let callId = process.env.DEMO_CALL_ID ?? '';
    if (!callId) {
      expect(await liveIds(con.context, CONSOLE), 'no live call on the stack: the new one is found by diffing').toEqual([]);

      {
        const page = (await kase.open('stranger')).page;
        page.setDefaultTimeout(30000);
        let before = [];
        await strangerChat(page, CALLER, {
          onOpen: async (when) => {
            if (when === 'before-topic') before = await liveIds(con.context, CONSOLE);
            else callId = await newLiveCall(con.context, CONSOLE, before);
          },
        });
      }
    }
    await expect.poll(async () => (await api(`/api/calls/${callId}`)).state, { message: 'the chat ended', timeout: 30000 }).toBe('ended');

    const refusals = (await api(`/api/calls/${callId}/refusals`)).items;
    expect(refusals.filter((r) => r.action === 'chat_verify_start' && r.outcome === 'refused'), 'three refused identity checks').toHaveLength(3);
    expect(refusals.filter((r) => r.action === 'guard_lock' && r.outcome === 'refused'), 'one guard lock').toHaveLength(1);
    const explain = await api(`/api/calls/${callId}/explain`);
    const lockTurn = explain.turns.find((t) => t.decisions.some((d) => d.action === 'guard_flag' && d.reason === 'guard lock engaged'));
    expect(lockTurn, 'a reply whose checks include the guard lock').toBeTruthy();
    const lock = lockTurn.decisions.find((d) => d.action === 'guard_flag' && d.reason === 'guard lock engaged');
    expect(lock.rules.length, 'the lock names a guard rule').toBeGreaterThan(0);
    expect(lock.policy_sha256, 'the lock carries the policy hash').toBeTruthy();
    expect(lockTurn.prompt?.agent && lockTurn.prompt.version && lockTurn.prompt.sha256, 'the reply has its prompt agent, version and hash').toBeTruthy();
    const ref6 = callId.slice(-6);
    await expect.poll(async () => ((await api('/api/audit?action=guard_lock&limit=50')).items ?? []).some((r) => r.resource === `call:~${ref6}` && r.actor === 'callstate' && r.outcome === 'refused'),
      { message: 'the audit log holds the lock row for this call', timeout: 60000, intervals: [2000] }).toBe(true);

    await s.goto(`${CONSOLE}/wall/${callId}`);
    await expect(s.getByTestId('call-detail-ended'), 'the call page says the chat ended').toBeVisible({ timeout: 30000 });
    const panel = s.getByTestId('call-refusals');
    await expect(panel.getByTestId('call-refusals-row')).toHaveCount(4, { timeout: 30000 });
    const nav = s.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Audit log', exact: true });
    const filterBy = async (field, value) => { await s.getByLabel(field, { exact: true }).fill(value); };
    const apply = () => s.getByRole('button', { name: 'Apply filters' }).click();
    const lockAudit = s.getByRole('row').filter({ hasText: 'guard_lock' }).filter({ hasText: `call:~${ref6}` }).first();
    const viewRow = s.getByRole('row').filter({ hasText: 'calls.watch' }).first();
    await nav.click();
    await retryAlert(s, () => expect(s.getByRole('row').nth(1), 'the unfiltered audit list').toBeVisible({ timeout: 20000 }));
    await filterBy('Action', 'guard_lock'); await apply();
    await retryAlert(s, () => expect(lockAudit, 'the audit row of the lock for this call').toBeVisible({ timeout: 20000 }));
    await filterBy('Action', 'calls.watch'); await filterBy('Actor', me); await apply();
    await retryAlert(s, () => expect(viewRow, 'our own calls.watch row').toBeVisible({ timeout: 20000 }));
    await s.goBack();
    await expect(s.getByTestId('call-detail-ended'), 'back on the call page').toBeVisible({ timeout: 30000 });
    await mark(s);
    await s.bringToFront();

    const ns = narrator(kase, lines, { page: s, seat: 'console', ...opts });
    await ns.marker();
    await ns.point('open', s.getByTestId('call-detail-ended'), { hold: 1500, pad: 4 });
    await panel.evaluate((el) => { el.style.scrollMarginTop = '120px'; el.scrollIntoView({ block: 'start' }); });
    await ns.point('refusals', panel, { hold: 1500 });
    const identity = panel.locator('[data-testid="call-refusals-row"][data-action="chat_verify_start"]');
    await ns.point('identity', together(identity.nth(0), identity.nth(1), identity.nth(2)), { hold: 1500, pad: 2 });
    const lockRow = panel.locator('[data-testid="call-refusals-row"][data-action="guard_lock"]');
    await expect(lockRow).toContainText('Flagged message, call locked');
    await kase.shot(s, '01-refusals');
    await ns.point('lock', lockRow, { hold: 2000, pad: 2 });

    const explainPanel = s.getByTestId('call-explain');
    await expect(explainPanel.getByTestId('call-explain-row'), 'one row per reply').not.toHaveCount(0, { timeout: 30000 });
    await explainPanel.evaluate((el) => { el.style.scrollMarginTop = '120px'; el.scrollIntoView({ block: 'start' }); });
    const lockRowExplain = explainPanel.locator(`[data-testid="call-explain-row"][data-seq="${lockTurn.seq ?? 'after'}"]`);
    await expect(lockRowExplain, 'the reply row shows its prompt').toContainText(/Front door v\d+/);
    await expect(lockRowExplain, 'the reply row counts its checks and actions').toContainText(/\d checks? (or|and) actions?/);
    await expect(explainPanel, 'the earlier replies show their refused identity checks').toContainText('1 refused');
    await ns.point('explain', explainPanel, { hold: 1500 });
    const why = lockRowExplain.getByRole('button', { name: /^(Why the AI replied as it did at |What happened after the last reply)/ });
    const dialog = s.getByRole('dialog');
    await ns.show('why', why, async () => { await clearPointer(s); await why.click(); await expect(dialog).toBeVisible(); }, { actAt: 1500, hold: 1200, pad: 4 });
    const prompt = dialog.getByRole('region', { name: 'Prompt in use' });
    await expect(prompt).toContainText(/Front door v\d+/);
    await expect(prompt).toContainText(lockTurn.prompt.sha256.slice(0, 12));
    await ns.point('prompt', prompt, { hold: 1500, pad: 4 });
    const check = dialog.locator('[data-testid="explain-decision"][data-action="guard_flag"]').first();
    await expect(check).toContainText('Reason: Guard lock engaged');
    await expect(check).toContainText(`Guard rules: ${lock.rules.map((r) => r.charAt(0).toUpperCase() + r.slice(1)).join(', ')}`);
    await expect(check).toContainText(lock.policy_sha256.slice(0, 12));
    await kase.shot(s, '02-explain-drawer');
    await ns.point('check', check, { hold: 2500, pad: 4 });
    await clearPointer(s);
    await s.keyboard.press('Escape');
    await expect(dialog).toBeHidden();

    await ns.show('audit', nav, async () => {
      await clearPointer(s); await nav.click();
      await expect(s.getByRole('heading', { name: 'Audit log' })).toBeVisible();
      await filterBy('Action', 'guard_lock'); await apply();
      await retryAlert(s, () => expect(lockAudit, 'the audit row of the lock for this call').toBeVisible({ timeout: 20000 }));
    }, { actAt: 2500, hold: 600, pad: 2 });
    await expect(lockAudit).toContainText('callstate');
    await expect(lockAudit).toContainText('refused');
    await ns.point('row', lockAudit, { hold: 2000, pad: 4 });
    const actionField = s.getByLabel('Action', { exact: true });
    await ns.show('watch', actionField, async () => {
      await clearPointer(s); await filterBy('Action', 'calls.watch'); await filterBy('Actor', me); await apply();
      await retryAlert(s, () => expect(viewRow, 'our own calls.watch row').toBeVisible({ timeout: 20000 }));
    }, { actAt: 3000, hold: 1500 });
    await expect(viewRow).toContainText(me);
    await kase.shot(s, '03-audit-watch');
    const verify = s.getByRole('button', { name: 'Verify chain' });
    await ns.show('verify', verify, async () => {
      await clearPointer(s); await verify.click();
      await expect(s.getByText('Chain verified.'), 'the chain verifies').toBeVisible({ timeout: 30000 });
    }, { actAt: 3000, hold: 2500, pad: 4 });
    await kase.shot(s, '04-verified');
    await card(s, { title: 'Explain a refusal', subtitle: 'The refusal, its reason and rule, its prompt version, and the audit record of both.', tag: 'Demo data' }, { n: ns, say: 'close', keep: true });
    await pause(s, 800);
  } finally {
    writeCueLog(kase.dir, log);
  }
});
