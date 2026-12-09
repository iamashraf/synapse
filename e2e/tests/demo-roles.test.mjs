// Offline checks of the demo harness role table and D11 expectations (no stack, no login): node --test e2e/tests/demo-roles.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { ROLES, parseRoster, expectation, navPaths, navByRoles } from '../demo/roles.mjs';

test('ROLES has the superuser entry and every role has a nav table row', () => {
  assert.equal(ROLES.superuser, 'superuser');
  for (const r of Object.keys(ROLES)) assert.ok(navByRoles()[r], r);
});

test('parseRoster reads table rows and the superuser tab row, ignores the rest', () => {
  const t = ['| name | roles | id | team | pw | code |', '|---|---|---|---|---|---|', '| demo-sup-1 | supervisor | s1 | A | pw-s | |',
    '| other-1 | agent | s2 | A | pw-o | |', '[bootstrap]', 'superuser\tsuperuser\tpw-su', 'x\ty\tz'].join('\n');
  assert.deepEqual(parseRoster(t), { 'demo-sup-1': 'pw-s', superuser: 'pw-su' });
  assert.deepEqual(parseRoster('| superuser | superuser | su-1 | | pw-t | |'), { superuser: 'pw-t' });
});

test('expectations follow nav-by-roles.json', () => {
  const nav = navByRoles();
  assert.equal(expectation('superuser', '/audit'), 'nav');
  assert.equal(expectation('superuser', '/agents'), 'nav');
  assert.equal(expectation('superuser', '/queue'), 'gated');
  assert.equal(expectation('agent', '/audit'), 'gated');
  assert.equal(expectation('agent', '/agents'), 'gated');
  assert.equal(expectation('admin', '/admin/privacy'), 'nav'); // admin holds every superuser power (ADR 0157)
  assert.equal(expectation('supervisor', '/admin/privacy'), 'gated');
  assert.equal(expectation('superuser', '/admin/privacy'), 'nav');
  assert.equal(expectation('superuser', '/no-such-page'), null);
  for (const r of Object.keys(ROLES)) for (const p of navPaths(r)) assert.equal(expectation(r, p, nav), 'nav');
  assert.deepEqual(navPaths('superuser'), nav.superuser.nav.map((n) => n.path));
});
