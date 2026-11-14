import { describe, expect, it } from 'vitest';
import { roleName, rolesFor } from './permissions';

describe('rolesFor', () => {
  it('lists the roles that hold a permission in plain words', () => {
    expect(rolesFor('calls.read')).toBe('an agent or a supervisor');
    expect(rolesFor('flows.read')).toBe('a supervisor or an administrator');
    expect(rolesFor('flows.read')).toBe('a supervisor or an administrator');
    expect(rolesFor('flows.draft')).toBe('an administrator');
    expect(rolesFor('desk.handle')).toBe('an agent');
    expect(rolesFor('audit.read')).toBe('an administrator');
  });
  it('names a role', () => {
    expect(roleName('supervisor')).toBe('a supervisor');
  });
});
