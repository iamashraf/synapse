import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import { hasUnsavedOptions, OptionsField } from './OptionsField';

describe('an options draft belongs to the flow editor that made it', () => {
  it('is gone when another flow editor opens, so a step with the same id there does not ask about it', async () => {
    const field = { name: 'options', kind: 'options', required: false };
    const { unmount } = render(<OptionsField draftKey="menu:options" value={{}} field={field} disabled={false} onChange={() => undefined} />);
    fireEvent.click(screen.getByRole('button', { name: 'Add option' }));
    unmount();
    expect(hasUnsavedOptions('menu')).toBe(true);
    setFixtureUser('admin');
    renderApp('/flows/card-lost?version=v003');
    await screen.findByRole('group', { name: 'Flow canvas' });
    expect(hasUnsavedOptions('menu')).toBe(false);
  });
});
