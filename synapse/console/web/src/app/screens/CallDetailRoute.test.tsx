import { describe, expect, it } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';

describe('call detail route', () => {
  it('fills the wall flow slot with the read-only flow, current step marked', async () => {
    setFixtureUser('supervisor');
    renderApp('/wall/a210');
    const canvas = await screen.findByRole('group', { name: 'Flow canvas' }, { timeout: 4000 });
    await waitFor(() => { expect(within(canvas).getByRole('button', { current: 'step' })).toBeTruthy(); });
  });
});
