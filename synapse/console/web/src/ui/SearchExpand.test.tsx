import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { SearchExpand } from './SearchExpand';

function Demo() {
  const [q, setQ] = useState('');
  return <><SearchExpand label="Search documents" value={q} onChange={setQ} /><output>{q}</output></>;
}

describe('SearchExpand', () => {
  it('starts as an icon button and opens into a focused field', async () => {
    const user = userEvent.setup();
    render(<Demo />);
    expect(screen.queryByRole('searchbox')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Search documents' }));
    expect(document.activeElement).toBe(screen.getByRole('searchbox', { name: 'Search documents' }));
  });

  it('opens by keyboard, reports typing, and Escape clears, closes and returns focus', async () => {
    const user = userEvent.setup();
    render(<Demo />);
    await user.tab();
    await user.keyboard('{Enter}');
    await user.keyboard('wire');
    expect(screen.getByRole('status').textContent).toBe('wire');
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('searchbox')).toBeNull();
    expect(screen.getByRole('status').textContent).toBe('');
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Search documents' }));
  });

  it('closes on blur only when empty', async () => {
    const user = userEvent.setup();
    render(<><Demo /><button>other</button></>);
    await user.click(screen.getByRole('button', { name: 'Search documents' }));
    await user.keyboard('x');
    await user.click(screen.getByRole('button', { name: 'other' }));
    expect(screen.getByRole('searchbox')).toBeTruthy();
    await user.clear(screen.getByRole('searchbox'));
    await user.click(screen.getByRole('button', { name: 'other' }));
    expect(screen.queryByRole('searchbox')).toBeNull();
  });
});
