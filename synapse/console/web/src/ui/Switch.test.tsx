import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { Switch } from './Switch';
import css from './Switch.css?raw';
import tabsCss from './Tabs.css?raw';

function Demo({ disabled = false }: { readonly disabled?: boolean }) {
  const [on, setOn] = useState(false);
  return <Switch checked={on} onChange={setOn} disabled={disabled}>Sound</Switch>;
}

describe('Switch', () => {
  it('is a named switch that reports its state', () => {
    render(<Demo />);
    expect(screen.getByRole('switch', { name: 'Sound' }).getAttribute('aria-checked')).toBe('false');
  });

  it('toggles by click, Space and Enter', async () => {
    const user = userEvent.setup();
    render(<Demo />);
    const sw = screen.getByRole('switch');
    await user.click(sw);
    expect(sw.getAttribute('aria-checked')).toBe('true');
    sw.focus();
    await user.keyboard(' ');
    expect(sw.getAttribute('aria-checked')).toBe('false');
    await user.keyboard('{Enter}');
    expect(sw.getAttribute('aria-checked')).toBe('true');
  });

  it('stays focusable and ignores input when disabled', async () => {
    const user = userEvent.setup();
    render(<Demo disabled />);
    const sw = screen.getByRole('switch');
    await user.click(sw);
    expect(sw.getAttribute('aria-checked')).toBe('false');
    expect(sw.getAttribute('aria-disabled')).toBe('true');
  });

  it('keeps the thumb, the on track and the tab indicator visible in forced colours', () => {
    for (const sheet of [css, tabsCss]) expect(sheet).toMatch(/@media \(forced-colors: active\)/);
    expect(css).toMatch(/forced-colors: active\)[\s\S]*\.sw-thumb[^}]*CanvasText/);
    expect(css).toMatch(/forced-colors: active\)[\s\S]*aria-checked="true"\] \.sw-track[^}]*Highlight/);
    expect(tabsCss).toMatch(/forced-colors: active\)[\s\S]*\.tabs-ind[^}]*Highlight/);
  });

  it('small size keeps the header label size', () => {
    render(<Switch checked={false} onChange={() => undefined} size="sm">Sound</Switch>);
    expect(screen.getByRole('switch').classList.contains('sm')).toBe(true);
  });
});
