// Demo users-and-invites (PL02): an admin adds a supervisor and gives them a team; the invite code becomes a login; the supervisor adds an agent and disables it.
// Narrated, two seats: admin (demo-admin-1), then the new supervisor (no roster login: a fresh made-up user). Storyboard and owner steps: demos/users-and-invites/README.md.
// CURRENT product: admins create supervisors and flow designers, supervisors create agents, there is no approval matrix (docs/tutorial/04-accounts-and-roles.md).
// Writes: one new supervisor and one new agent with made-up names (users-and-invites-xxxxxx), and a team assignment. Users are never deleted: the agent ends Disabled,
// and the spec disables the new supervisor at the end (off camera), so no login is left. Both rows stay in the user list for good.
// Invite codes and passwords stay in memory, are blurred on screen and are never logged. Refuses without DEMO_CONFIRM=1. No fixture dry run (it needs real activation).
// Clips: scripts/demo_narration.sh users-and-invites.
// Mux: node scripts/demo_narrated_mux.mjs $D $D/users-and-invites-demo.mp4 --seat admin=$D/admin.webm --seat supervisor=$D/supervisor.webm
import { test, expect, signIn, CONSOLE, pickOptionByLabel } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { freshName, strongPassword, disableUser } from './platform-lib.mjs';

const ID = 'users-and-invites';
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
const BLUR = `document.addEventListener('DOMContentLoaded', () => { const s = new CSSStyleSheet(); s.replaceSync('output.users-code, .act-code input { filter: blur(7px); }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, s]; });`; // CSSOM: the CSP blocks an injected <style>, which left the codes readable
const TEAM = 'Team Alpha';

test(`${ID} each role creates the one below; an invite becomes a login`, async ({ kase }) => {
  test.setTimeout(8 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this creates two users on the live console. Set DEMO_CONFIRM=1.');
  const SUP = freshName(ID.slice(0, 12)), AGENT = freshName('users-agent'), PASSWORD = strongPassword();
  const log = { marker: 0, cues: [] };
  const lines = loadLines(ID);
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };
  const a = await kase.open('admin', { initScript: COVER + BLUR });
  a.page.setDefaultTimeout(30000);
  const na = narrator(kase, lines, { page: a.page, seat: 'admin', ...opts });
  let supId = '', adminCsrf = '', code = '';
  try {
    adminCsrf = await signIn(a.context, 'admin');
    await a.context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: new URL(CONSOLE).origin });
    await a.page.goto(`${CONSOLE}/users`);
    await expect(a.page.getByRole('heading', { name: 'Users' })).toBeVisible({ timeout: 30000 });
    await demoTag(a.page);
    await na.marker();

    await test.step('open', async () => {
      await card(a.page, { title: 'Users and invites', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n: na, say: ['cold-1', 'title'] });
    });

    await test.step('1 the admin adds a supervisor', async () => {
      await na.point('admin-open', a.page.getByRole('heading', { name: 'Users' }), { hold: 1200 });
      const add = a.page.getByRole('button', { name: 'Add user' });
      await na.show('add', add, async () => { await clearPointer(a.page); await add.click(); }, { actAt: 1500, hold: 600 });
      const dialog = a.page.getByRole('dialog');
      await dialog.getByLabel('Username').click();
      await typeSlow(a.page, SUP);
      await dialog.getByRole('radio', { name: 'Supervisor' }).click();
      await expect(dialog.getByRole('radio', { name: 'Supervisor' })).toBeChecked();
      const created = a.page.waitForResponse((r) => r.url().endsWith('/api/users') && r.request().method() === 'POST');
      await dialog.getByRole('button', { name: 'Create user' }).click();
      const body = await (await created).json();
      supId = body.user.id;
      code = body.invite.code; // memory only; it goes to the second seat in memory
      const invite = a.page.getByRole('dialog', { name: `Invite for ${SUP}` });
      await expect(invite).toBeVisible();
      await na.point('invite', invite.getByLabel('Invite code'), { hold: 2000 });
      await invite.getByRole('button', { name: 'Copy code' }).click();
      await expect(invite.getByRole('button', { name: 'Copied' })).toBeVisible();
      await kase.shot(a.page, '01-invite');
      await invite.getByRole('button', { name: 'Done' }).click();
      const row = a.page.getByRole('row').filter({ hasText: SUP });
      await expect(row).toContainText('Invited');
      await na.point('row', row, { hold: 1500 });
      const team = a.page.getByRole('button', { name: `Assign a team to ${SUP}` });
      await na.show('team', team, async () => { await clearPointer(a.page); await team.click(); }, { actAt: 1500, hold: 600 });
      const td = a.page.getByRole('dialog');
      await pickOptionByLabel(a.page, td.getByRole('combobox', { name: 'Team' }), TEAM);
      await td.getByRole('button', { name: `Move ${SUP}` }).click();
      await expect(a.page.getByText(`${SUP} is in ${TEAM}.`)).toBeVisible();
      await pause(a.page, 1200);
    });

    // seat 2: the new supervisor, no session, no roster login
    const b = await kase.open('supervisor', { initScript: COVER + BLUR });
    b.page.setDefaultTimeout(30000);
    await b.context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: new URL(CONSOLE).origin });
    const nb = narrator(kase, lines, { page: b.page, seat: 'supervisor', ...opts });
    await test.step('2 the invite becomes a login', async () => {
      await b.page.goto(`${CONSOLE}/activate`);
      await expect(b.page.getByRole('heading', { name: 'Activate your account' })).toBeVisible({ timeout: 30000 });
      await demoTag(b.page);
      await b.page.bringToFront();
      await nb.marker();
      await chapterCard(b.page, nb, { title: 'The new supervisor' }, { say: ['activate'] });
      await b.page.getByLabel('Username').click();
      await typeSlow(b.page, SUP);
      await b.page.getByLabel('Invite code').click();
      await typeSlow(b.page, code);
      await nb.point('password', b.page.getByLabel('New password', { exact: true }), { hold: 800 });
      await b.page.getByLabel('New password', { exact: true }).click();
      await typeSlow(b.page, PASSWORD);
      await b.page.getByLabel('Repeat new password').click();
      await typeSlow(b.page, PASSWORD);
      await expect(b.page.getByText('Your new password must have')).toBeVisible();
      await b.page.getByRole('button', { name: 'Activate account' }).click();
      await expect(b.page.getByText('Your account is ready')).toBeVisible();
      await nb.point('ready', b.page.getByText('Your account is ready'), { hold: 1200 });
      await b.page.getByRole('link', { name: 'Go to sign in' }).or(b.page.getByRole('button', { name: 'Go to sign in' })).click();
      await b.page.getByLabel('Username').fill(SUP);
      await b.page.getByLabel('Password', { exact: true }).fill(PASSWORD);
      await b.page.getByRole('button', { name: 'Sign in' }).click();
      await expect(b.page.getByRole('navigation', { name: 'Main' })).toBeVisible({ timeout: 30000 });
    });

    await test.step('3 the supervisor adds an agent, then disables it', async () => {
      const users = b.page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Users', exact: true });
      await nb.show('mine', users, async () => { await clearPointer(b.page); await users.click(); }, { actAt: 1500, hold: 800 });
      const listed = b.page.getByRole('table', { name: 'Users list' }).locator('tbody tr');
      await expect(listed.first()).toBeVisible();
      for (const r of await listed.all()) await expect(r).toContainText(TEAM); // 'mine': only their own team's agents
      const add = b.page.getByRole('button', { name: 'Add agent' });
      await nb.show('add-agent', add, async () => { await clearPointer(b.page); await add.click(); }, { actAt: 1500, hold: 600 });
      const dialog = b.page.getByRole('dialog');
      await dialog.getByLabel('Username').click();
      await typeSlow(b.page, AGENT);
      await dialog.getByRole('button', { name: 'Create user' }).click();
      const invite = b.page.getByRole('dialog', { name: `Invite for ${AGENT}` });
      await expect(invite).toBeVisible();
      await nb.point('invite-agent', invite.getByLabel('Invite code'), { hold: 1800 });
      await invite.getByRole('button', { name: 'Copy code' }).click();
      await invite.getByRole('button', { name: 'Done' }).click();
      const row = b.page.getByRole('row').filter({ hasText: AGENT });
      await expect(row).toContainText('Invited');
      const off = b.page.getByRole('button', { name: `Disable ${AGENT}` });
      await nb.show('disable', off, async () => { await clearPointer(b.page); await off.click(); }, { actAt: 1500, hold: 600 });
      const confirm = b.page.getByRole('dialog');
      await expect(confirm).toContainText('Their history stays.');
      await nb.point('history', confirm, { hold: 1800 });
      await confirm.getByRole('button', { name: `Disable ${AGENT}` }).click();
      await expect(b.page.getByText(`${AGENT} is disabled.`)).toBeVisible();
      await expect(row).toContainText('Disabled');
      await kase.shot(b.page, '02-disabled');
      await nb.point('disabled', row, { hold: 1500 });
      await card(b.page, { title: 'Users and invites', subtitle: 'Each role created the one below. Not shown: roles, a second team, a reset password (there is none).', tag: 'Demo data' }, { n: nb, say: ['limits'], keep: true });
      await pause(b.page, 800);
    });
  } finally {
    na.write(); // one shared cue log for both seats
    if (supId && adminCsrf) await disableUser(a.context, adminCsrf, supId).catch(() => {}); // no login left behind
  }
});
