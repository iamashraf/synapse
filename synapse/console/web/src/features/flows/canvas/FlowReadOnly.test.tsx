import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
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
    expect(current.getAttribute('aria-label')).toBe('Shall I block it now?, Confirm');
    expect(canvas.querySelectorAll('.flows-canvas-edge-label.is-path')).toHaveLength(3);
  });

  it('brings its own height, so a parent without one cannot collapse it', async () => {
    setFixtureUser('supervisor');
    renderWithProviders(<FlowReadOnly flow="card-lost" version="v002" currentStep={null} path={[]} />);
    const canvas = await screen.findByRole('group', { name: 'Flow canvas' });
    expect(canvas.closest('.flows-canvas-frame')).not.toBeNull();
    expect(canvas.closest('.flows-canvas-frame')?.classList.contains('is-compact')).toBe(false);
  });

  it('has a compact size', async () => {
    setFixtureUser('supervisor');
    renderWithProviders(<FlowReadOnly flow="card-lost" version="v002" currentStep={null} path={[]} size="compact" />);
    const canvas = await screen.findByRole('group', { name: 'Flow canvas' });
    expect(canvas.closest('.flows-canvas-frame')?.classList.contains('is-compact')).toBe(true);
  });
});
