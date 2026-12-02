import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type * as canvas from '../canvas';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';

// A drag between handles cannot run in jsdom: the canvas gets one extra button that reports the same callback.
vi.mock('../canvas', async (importOriginal) => {
  const real = await importOriginal<typeof canvas>();
  return {
    ...real,
    FlowCanvas: (props: Parameters<typeof real.FlowCanvas>[0]) => (
      <>
        <real.FlowCanvas {...props} />
        <button type="button" onClick={() => { props.onConnect?.('greet', 'finish'); }}>drag greet to finish</button>
      </>
    ),
  };
});

describe('a connection dragged on the canvas', () => {
  it('adds nothing by itself: it opens Connections with the target set and focus on Event', async () => {
    setFixtureUser('admin');
    renderApp('/flows/card-lost?version=v003');
    await screen.findByRole('group', { name: 'Flow canvas' });
    const edges = document.querySelectorAll('.flows-canvas-edge').length;
    await userEvent.click(screen.getByRole('button', { name: 'drag greet to finish' }));
    const panel = screen.getByRole('complementary', { name: 'Step settings' });
    expect(within(panel).getByText('greet', { selector: '.flows-inspector-title' })).toBeTruthy();
    const form = within(panel).getByRole('form', { name: 'Connect this step' });
    expect(within(form).getByRole('combobox', { name: 'Target step' }).textContent).toBe('finish');
    expect(document.activeElement).toBe(within(form).getByRole('combobox', { name: 'Event' }));
    expect(screen.queryByText('Unsaved changes')).toBeNull();
    expect(document.querySelectorAll('.flows-canvas-edge').length).toBe(edges);
  });
});
