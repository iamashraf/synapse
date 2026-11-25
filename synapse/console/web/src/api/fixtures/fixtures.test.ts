import { describe, expect, it } from 'vitest';
import { request } from '../client';
import { endpoints } from '../endpoints';
import { setFixtureUser } from './control';
import { fixtureUsers } from './data';

describe('fixture API', () => {
  it('serves three users that pass the same shape check as the real API', async () => {
    for (const key of ['agent', 'supervisor', 'admin'] as const) {
      setFixtureUser(key);
      const me = await request(endpoints.me);
      expect(me.id).toBe(fixtureUsers[key].id);
    }
  });

  it('gives each role only its own permissions and navigation', async () => {
    setFixtureUser('agent');
    const agent = await request(endpoints.me);
    expect(agent.permissions).toEqual(['calls.read', 'desk.handle', 'desk.transfer']);
    setFixtureUser('supervisor');
    expect((await request(endpoints.me)).permissions).toEqual(['calls.read', 'calls.watch', 'calls.monitor', 'flows.read', 'lines.read', 'routing.mode', 'reviews.read', 'reviews.score', 'answer.read', 'answer.review', 'cost.read', 'audit.read', 'customers.unlock']);
    setFixtureUser('admin');
    const admin = await request(endpoints.me);
    // Admins hold no calls.* permission (contract v1.6b).
    expect(admin.permissions).toEqual(['flows.read', 'lines.read', 'flows.draft', 'flows.publish', 'lines.bind', 'users.read', 'users.manage', 'routing.mode', 'retrieval.read', 'retrieval.write', 'tools.read', 'tools.draft', 'tools.transition', 'studio.chat', 'document.read', 'document.approve', 'document.withdraw']);
    expect(admin.role).toBe('admin');
    expect(admin.nav.map((entry) => entry.path)).toContain('/flows');
  });

  it('answers 403 where the role lacks the permission', async () => {
    setFixtureUser('agent');
    await expect(request(endpoints.calls)).rejects.toMatchObject({ status: 403 });
    setFixtureUser('supervisor');
    expect((await request(endpoints.calls)).items.length).toBeGreaterThan(0);
  });

  it('can be told to be empty, broken or forbidden', async () => {
    setFixtureUser('supervisor');
    expect((await request(endpoints.calls, { scenario: 'empty' })).items).toEqual([]);
    await expect(request(endpoints.calls, { scenario: 'error' })).rejects.toMatchObject({ status: 500, ref: 'e-7f31c2' });
    await expect(request(endpoints.calls, { scenario: 'forbidden' })).rejects.toMatchObject({ status: 403 });
  });

  it('can hang until aborted', async () => {
    const controller = new AbortController();
    const pending = request(endpoints.calls, { scenario: 'hang', signal: controller.signal });
    controller.abort();
    await expect(pending).rejects.toMatchObject({ kind: 'aborted' });
  });

  it('keeps presence writes and 404s typed', async () => {
    setFixtureUser('agent');
    expect(await request(endpoints.setMyPresence, { body: { presence: 'not_ready' } })).toEqual({ presence: 'not_ready' });
    setFixtureUser('supervisor');
    await expect(request(endpoints.call, { params: { id: 'nope' } })).rejects.toMatchObject({ status: 404 });
    expect((await request(endpoints.call, { params: { id: 'a210' } })).id).toBe('a210');
  });

  it('holds only fake data: no email address, no secret-looking value', () => {
    const text = JSON.stringify(fixtureUsers);
    expect(text).not.toMatch(/@/);
    expect(text).not.toMatch(/(password|secret|token)"\s*:/i);
  });
});
