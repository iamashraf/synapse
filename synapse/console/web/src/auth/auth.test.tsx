import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setFixtureUser, type FixtureUserKey } from '@/api/fixtures/control';
import type { Permission } from '@/api';
import { testQueryClient } from '@/test/helpers';
import { AuthProvider, useCan, useSession } from './AuthProvider';
import { Can } from './Can';
import { can } from './permissions';

describe('can()', () => {
  const me = { permissions: ['call.context', 'call.listen'] };

  it('allows what the user holds', () => {
    expect(can(me, 'call.context')).toBe(true);
  });

  it('denies what the user does not hold', () => {
    expect(can(me, 'admin.users.manage')).toBe(false);
  });

  it('denies an action nobody listed', () => {
    expect(can(me, 'not.a.real.action' as Permission)).toBe(false);
    expect(can({ permissions: [] }, 'call.context')).toBe(false);
  });

  it('denies with no session', () => {
    expect(can(undefined, 'call.context')).toBe(false);
  });

  it('needs the resource to allow it too, when a resource is given', () => {
    expect(can(me, 'call.listen', { can: ['call.listen'] })).toBe(true);
    expect(can(me, 'call.listen', { can: ['call.context'] })).toBe(false);
    expect(can(me, 'call.listen', { can: [] })).toBe(false);
  });
});

function Probe() {
  const session = useSession();
  const canNow = useCan();
  if (session.status !== 'ready') return <p>loading</p>;
  return (
    <>
      <p>signed in as {session.me.name}</p>
      <Can action="call.takeover" fallback={<p>Take over is not shown.</p>}>
        <button type="button">Take over</button>
      </Can>
      <Can action="call.listen" resource={{ can: ['call.context'] }}>
        <button type="button">Listen</button>
      </Can>
      <p>{canNow('call.context') ? 'may see context' : 'no context'}</p>
    </>
  );
}

function renderAs(user: FixtureUserKey) {
  setFixtureUser(user);
  render(
    <QueryClientProvider client={testQueryClient()}>
      <AuthProvider>
        <Probe />
      </AuthProvider>
    </QueryClientProvider>,
  );
}

describe('<Can>', () => {
  it('leaves a control out of the DOM when the role never allows it', async () => {
    renderAs('agent');
    await screen.findByText('signed in as Ava Agent');
    expect(screen.queryByRole('button', { name: 'Take over' })).toBeNull();
    expect(screen.getByText('Take over is not shown.')).toBeTruthy();
  });

  it('shows the control when the role allows it', async () => {
    renderAs('supervisor');
    await screen.findByText('signed in as Sol Supervisor');
    expect(screen.getByRole('button', { name: 'Take over' })).toBeTruthy();
  });

  it('hides a control the resource does not allow, even though the role does', async () => {
    renderAs('supervisor');
    await screen.findByText('signed in as Sol Supervisor');
    expect(screen.queryByRole('button', { name: 'Listen' })).toBeNull();
  });
});
