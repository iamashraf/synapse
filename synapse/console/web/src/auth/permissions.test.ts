import { describe, expect, it } from 'vitest';
import { roleName, rolesFor } from './permissions';

describe('rolesFor', () => {
  it('lists the roles that hold a permission in plain words', () => {
    expect(rolesFor('calls.read')).toBe('an agent or a supervisor');
    expect(rolesFor('flows.read')).toBe('a supervisor, a flow designer, an administrator or a superuser');
    expect(rolesFor('flows.draft')).toBe('a flow designer, an administrator or a superuser');
    expect(rolesFor('desk.handle')).toBe('an agent or a supervisor');
    expect(rolesFor('answer.review')).toBe('a supervisor');
    expect(rolesFor('audit.read')).toBe('a supervisor, an administrator or a superuser');
    expect(rolesFor('tools.read')).toBe('a flow designer or an administrator');
    expect(rolesFor('teams.assign')).toBe('a supervisor or an administrator');
    expect(rolesFor('retrieval.read')).toBe('a flow designer or an administrator');
    expect(rolesFor('users.manage')).toBe('an administrator or a superuser');
  });
  it('names a role', () => {
    expect(roleName('superuser')).toBe('a superuser');
    expect(roleName('supervisor')).toBe('a supervisor');
    expect(roleName(['admin', 'supervisor'])).toBe('an administrator and a supervisor');
  });
});
