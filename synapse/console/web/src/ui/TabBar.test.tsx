import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { TabBar } from './TabBar';

function Harness() {
  const [value, setValue] = useState<'a' | 'b' | 'c'>('a');
  return <TabBar panelId="p" label="Views" value={value} onChange={setValue} options={[{ value: 'a', label: 'One' }, { value: 'b', label: 'Two' }, { value: 'c', label: 'Three' }]} />;
}

describe('TabBar', () => {
  it('is a tab list with one selected tab in the Tab order, moved by the arrow keys, Home and End', async () => {
    render(<Harness />);
    expect(screen.getByRole('tablist', { name: 'Views' })).toBeTruthy();
    const tab = (name: string) => screen.getByRole('tab', { name });
    expect(tab('One').getAttribute('aria-selected')).toBe('true');
    expect(tab('One').getAttribute('aria-controls')).toBe('p');
    expect(tab('Two').id).toBe('p-tab-b');
    expect(tab('Two').getAttribute('tabindex')).toBe('-1');
    tab('One').focus();
    await userEvent.keyboard('{ArrowRight}');
    expect(tab('Two').getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(tab('Two'));
    await userEvent.keyboard('{End}');
    expect(document.activeElement).toBe(tab('Three'));
    await userEvent.keyboard('{ArrowRight}');
    expect(document.activeElement).toBe(tab('One'));
    await userEvent.keyboard('{ArrowLeft}');
    expect(tab('Three').getAttribute('aria-selected')).toBe('true');
    await userEvent.keyboard('{Home}');
    expect(document.activeElement).toBe(tab('One'));
  });
});
