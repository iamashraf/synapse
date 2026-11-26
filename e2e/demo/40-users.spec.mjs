// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 40: an admin adds a person, sees the one-time invite (blurred), puts them in a team and disables them.
// Run: DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/40-users.spec.mjs   (offline: DEMO_FIXTURES=1, see demos/narration-kit.md)
// Leaves one disabled user behind: the console cannot delete users. Each take needs an unused name: DEMO_NEWHIRE (default demo-newhire).
import { writeFileSync } from 'node:fs';
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { typeSlow } from './ui.mjs';

const ID = '40-users';
const NAME = process.env.DEMO_NEWHIRE ?? 'demo-newhire';
const TEAM = 'demo-team'; // created only when the console has no team at all

test(`${ID} add a person, invite, team, disable`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drives the live console. Set DEMO_CONFIRM=1.');
  if (!/^[a-z0-9._-]{3,32}$/.test(NAME)) throw new Error('DEMO_NEWHIRE must be 3 to 32 characters: a-z, 0-9, dot, underscore, hyphen');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  const writes = [];
  const logWrite = (what) => { writes.push({ at: new Date().toISOString(), what }); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); }; // no flows/ write here: nothing to back up
  const origin = new URL(CONSOLE).origin;
  let csrf = '', made = false, disabled = false;
  const row = page.getByRole('row').filter({ hasText: NAME });
  try {
    csrf = await signIn(context, 'admin');
    await page.goto(`${CONSOLE}/users`);
    await useRole(page, 'admin');
    await expect(page.getByRole('heading', { level: 1, name: 'Users' })).toBeVisible();
    await expect(page.getByRole('table', { name: 'Users list' })).toBeVisible();
    await expect(row, `${NAME} is already in the list: set DEMO_NEWHIRE to an unused name`).toHaveCount(0);
    await page.evaluate(() => { new MutationObserver(() => { for (const el of document.querySelectorAll('.users-code')) el.style.filter = 'blur(10px)'; }).observe(document.body, { childList: true, subtree: true }); }); // the invite code never shows in clear on video
    await n.marker();

    await n.say('intro');
    await n.say('list');

    // Teams: shown, and one is created only if there is none (a person needs a team to move into)
    await page.getByRole('button', { name: 'Teams', exact: true }).click();
    const teams = page.getByRole('dialog', { name: 'Teams' });
    await expect(teams).toBeVisible();
    await n.say('teams');
    if (await teams.getByText('There are no teams yet.').count()) {
      logWrite(`create team ${TEAM}`);
      await teams.getByLabel('New team name').fill(TEAM);
      await teams.getByRole('button', { name: 'Create team' }).click();
      await expect(teams.getByText(TEAM)).toBeVisible();
    }
    await teams.getByRole('button', { name: 'Close' }).click();

    // an admin adds a supervisor (the role one level down); a supervisor adds agents
    const typing = await n.say('add', { wait: false });
    await page.getByRole('button', { name: 'Add supervisor' }).click();
    const add = page.getByRole('dialog', { name: 'Add a supervisor' });
    await expect(add).toBeVisible();
    await add.getByLabel('Username').click();
    await typeSlow(page, NAME);
    await typing.done();
    logWrite(`create user ${NAME} (supervisor)`);
    await add.getByRole('button', { name: 'Create user' }).click();
    const invite = page.getByRole('dialog', { name: `Invite for ${NAME}` });
    await expect(invite.or(add.getByText('That username is already used. Choose another.'))).toBeVisible();
    if (!(await invite.isVisible())) throw new Error(`${NAME} was used before (the console keeps disabled users): set DEMO_NEWHIRE to an unused name`);
    made = true;
    await expect(invite.getByText('Valid until')).toBeVisible();
    await expect(invite.getByText('Staff ID')).toBeVisible();
    await expect(invite.getByLabel('Invite code')).toBeVisible();
    await expect(invite.getByText('This code is shown once. Give it to them with their username. It works one time.')).toBeVisible();
    await n.say('invite');
    await n.say('once');
    await invite.getByRole('button', { name: 'Done' }).click();
    await expect(invite).toBeHidden();
    await expect(row).toContainText('Invited');
    await n.say('invited');

    const team = await n.say('team', { wait: false });
    await row.getByRole('button', { name: `Assign a team to ${NAME}` }).click();
    const move = page.getByRole('dialog', { name: `Team for ${NAME}` });
    await expect(move).toBeVisible();
    const pick = move.getByLabel('Team');
    await pick.click();
    const options = page.getByRole('option');
    await expect.poll(() => options.count()).toBeGreaterThan(1); // "No team" plus at least one team
    const teamName = (await options.nth(1).textContent()).trim();
    await options.nth(1).click();
    await page.locator('[role="listbox"]:visible').waitFor({ state: 'hidden' });
    await team.done();
    logWrite(`assign ${NAME} to team ${teamName}`);
    await move.getByRole('button', { name: `Move ${NAME}` }).click();
    await expect(page.getByRole('status').filter({ hasText: `${NAME} is in ${teamName}.` })).toBeVisible();
    await expect(row).toContainText(teamName);
    await n.say('team-done');

    const off = await n.say('disable', { wait: false });
    await row.getByRole('button', { name: `Disable ${NAME}` }).click();
    const confirm = page.getByRole('dialog', { name: `Disable ${NAME}?` });
    await expect(confirm.getByText('cannot sign in until you enable them again. Their history stays.')).toBeVisible();
    await off.done();
    logWrite(`disable ${NAME}`);
    await confirm.getByRole('button', { name: `Disable ${NAME}` }).click();
    await expect(page.getByRole('status').filter({ hasText: `${NAME} is disabled.` })).toBeVisible();
    disabled = true;
    await expect(row).toContainText('Disabled');
    await n.say('outro');
  } finally {
    n.write();
    if (made && !disabled && !FIXTURES) { // the take stopped half way: leave no live invite or active account behind
      try {
        const list = await (await context.request.get(`${CONSOLE}/api/users`)).json();
        const id = list.items.find((u) => u.name === NAME)?.id;
        if (id) { await context.request.post(`${CONSOLE}/api/users/${id}/disable`, { headers: { 'x-csrf-token': csrf, origin } }); logWrite(`cleanup: disable ${NAME}`); }
      } catch { /* the README says how to disable it by hand */ }
    }
  }
});
