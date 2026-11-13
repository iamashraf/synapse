import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { Tabs } from './Tabs';

const tabs = [
  { id: 'calls', label: 'Calls', content: <p>Calls panel</p> },
  { id: 'agents', label: 'Agents', content: <p>Agents panel</p> },
  { id: 'queues', label: 'Queues', content: <p>Queues panel</p> },
];

describe('Tabs', () => {
  it('has a tablist, tabs and one visible tabpanel, with only the selected tab in the tab order', () => {
    render(<Tabs label="Demo" tabs={tabs} />);
    expect(screen.getByRole('tablist', { name: 'Demo' })).toBeTruthy();
    expect(screen.getAllByRole('tab')).toHaveLength(3);
    expect(screen.getByRole('tab', { name: 'Calls' }).getAttribute('tabindex')).toBe('0');
    expect(screen.getByRole('tab', { name: 'Agents' }).getAttribute('tabindex')).toBe('-1');
    expect(screen.getByRole('tabpanel').textContent).toBe('Calls panel');
  });

  it('moves and selects with the arrow keys, wraps, and jumps with Home and End', async () => {
    render(<Tabs label="Demo" tabs={tabs} />);
    screen.getByRole('tab', { name: 'Calls' }).focus();
    await userEvent.keyboard('{ArrowRight}');
    expect(screen.getByRole('tab', { name: 'Agents' }).getAttribute('aria-selected')).toBe('true');
    expect(screen.getByRole('tabpanel').textContent).toBe('Agents panel');
    expect(document.activeElement).toBe(screen.getByRole('tab', { name: 'Agents' }));

    await userEvent.keyboard('{End}');
    expect(screen.getByRole('tab', { name: 'Queues' }).getAttribute('aria-selected')).toBe('true');
    await userEvent.keyboard('{ArrowRight}');
    expect(screen.getByRole('tab', { name: 'Calls' }).getAttribute('aria-selected')).toBe('true');
    await userEvent.keyboard('{ArrowLeft}');
    expect(screen.getByRole('tab', { name: 'Queues' }).getAttribute('aria-selected')).toBe('true');
    await userEvent.keyboard('{Home}');
    expect(screen.getByRole('tab', { name: 'Calls' }).getAttribute('aria-selected')).toBe('true');
  });

  it('selects on click', async () => {
    render(<Tabs label="Demo" tabs={tabs} />);
    await userEvent.click(screen.getByRole('tab', { name: 'Queues' }));
    expect(screen.getByRole('tabpanel').textContent).toBe('Queues panel');
  });
});
