import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { seedFixtureFlowLive } from '@/api/fixtures/assistant';
import { setFixtureUser } from '@/api/fixtures/control';
import { lostCardV4 } from '@/api/fixtures/lostCardLine';
import { renderWithProviders } from '@/test/helpers';
import { FlowReadOnly } from './index';

describe('FlowReadOnly', () => {
  it('renders card-lost@v002 with its current step and path', async () => {
    setFixtureUser('supervisor');
    renderWithProviders(
      <FlowReadOnly
        flow="card-lost"
        version="v002"
        currentStep="confirm_block"
        path={[
          { step: 'greet', event: 'done', at: 't1' },
          { step: 'ask_card', event: 'collected', at: 't2' },
          { step: 'assist', event: 'done', at: 't3' },
          { step: 'confirm_block', event: 'yes', at: 't4' },
        ]}
      />,
    );
    const canvas = await screen.findByRole('group', { name: 'Flow canvas' });
    const current = await within(canvas).findByRole('button', { current: 'step' });
    expect(current.getAttribute('aria-label')).toBe('confirm_block, Confirm');
    expect(canvas.querySelectorAll('.flows-canvas-edge-label.is-path')).toHaveLength(3);
  });

  it('brings its own height, so a parent without one cannot collapse it', async () => {
    setFixtureUser('supervisor');
    renderWithProviders(<FlowReadOnly flow="card-lost" version="v002" currentStep={null} path={[]} />);
    const canvas = await screen.findByRole('group', { name: 'Flow canvas' });
    expect(canvas.closest('.flows-canvas-frame')).not.toBeNull();
    expect(canvas.closest('.flows-canvas-frame')?.classList.contains('is-compact')).toBe(false);
  });

  it('reads a studio flow version from the studio, not flows/', async () => {
    setFixtureUser('supervisor');
    seedFixtureFlowLive('dr_one_flow', 'v001', lostCardV4);
    renderWithProviders(<FlowReadOnly flow="dr_one_flow" version="v001" source="studio" currentStep="front" path={[]} />);
    const canvas = await screen.findByRole('group', { name: 'Flow canvas' });
    expect(await within(canvas).findByRole('button', { current: 'step' })).toBeTruthy();
    expect(screen.queryByText('Could not load this flow version.')).toBeNull();
  });

  it('says a vanished flow version is gone and lists the call steps instead', async () => {
    setFixtureUser('supervisor');
    renderWithProviders(
      <FlowReadOnly
        flow="dr_gone_flow"
        version="v009"
        source="studio"
        currentStep="b"
        path={[
          { step: 'a', event: 'done', at: 't1' },
          { step: 'b', event: 'yes', at: 't2' },
          { step: 'a', event: 'again', at: 't3' },
        ]}
      />,
    );
    expect(await screen.findByText('This flow version is no longer in the studio.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /retry|try again/i })).toBeNull();
    const steps = within(screen.getByRole('list', { name: 'Steps' })).getAllByRole('listitem');
    expect(steps.map((li) => li.textContent)).toEqual(['a', 'b']);
    expect(steps[1]?.getAttribute('aria-current')).toBe('step');
  });

  it('has a compact size', async () => {
    setFixtureUser('supervisor');
    renderWithProviders(<FlowReadOnly flow="card-lost" version="v002" currentStep={null} path={[]} size="compact" />);
    const canvas = await screen.findByRole('group', { name: 'Flow canvas' });
    expect(canvas.closest('.flows-canvas-frame')?.classList.contains('is-compact')).toBe(true);
  });
});
