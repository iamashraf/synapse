import { describe, expect, it } from 'vitest';
import openapi from '@/api/openapi.json';
import { ROLE_ORDER, usersEndpoints } from './queries';

/** The live row that blanked /users: a demo-made flow designer, activated then disabled (no invite, no team). */
const row27 = {
  id: '27', staff_id: 'fd-0003', name: 'one-console-2f2cb7', role: 'flow_designer', roles: ['flow_designer'],
  status: 'disabled', disabled: true, must_change_password: false, created_at: '2026-12-02T18:00:00Z',
  invite_expires_at: null, team: null, can: ['enable'],
};
const other = { ...row27, id: '1', staff_id: 'adm-0001', name: 'demo-admin-1', role: 'admin', roles: ['admin'], status: 'active', disabled: false, can: [] };

describe('GET /api/users parsing', () => {
  it('reads the row 27 shape', () => {
    expect(usersEndpoints.users.parse({ items: [row27] }).items[0]).toMatchObject({ name: 'one-console-2f2cb7', role: 'flow_designer', status: 'disabled' });
  });

  it('knows every role the server can send (openapi Role enum)', () => {
    expect([...ROLE_ORDER].sort()).toEqual([...openapi.components.schemas.UserItem.properties.role.enum].sort());
  });

  it('drops one row it cannot read instead of failing the whole list', () => {
    const items = usersEndpoints.users.parse({ items: [other, { ...row27, role: 'auditor', roles: ['auditor'] }] }).items;
    expect(items.map((u) => u.name)).toEqual(['demo-admin-1']);
    expect(usersEndpoints.users.parse({ items: [other, { ...row27, role: 'auditor' }] }).dropped).toBe(1);
  });

  it('still fails when the envelope itself is wrong', () => {
    expect(() => usersEndpoints.users.parse({ items: 'nope' })).toThrow();
  });
});
