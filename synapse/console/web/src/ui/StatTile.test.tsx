import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { StatTile } from './StatTile';

const sources = import.meta.glob<string>('/src/**/*.{css,tsx}', { query: '?raw', import: 'default', eager: true });
const own = (path: string) => path.startsWith('/src/ui/StatTile') || path === '/src/styles/tokens.css';

describe('StatTile', () => {
  it('shows the figure, the label under it and the change', () => {
    const { container } = render(<StatTile value="04:12" label="Average handle" change="+0:20 vs last hour" />);
    expect([...container.querySelectorAll('.stat > *')].map((e) => e.textContent)).toEqual(['04:12', 'Average handle', '+0:20 vs last hour']);
  });

  it('reads a missing figure by its label', () => {
    render(<StatTile value="-" label="Service level" nilLabel="No data for service level" />);
    expect(screen.getByRole('img', { name: 'No data for service level' }).classList.contains('nil')).toBe(true);
  });

  it('is the only stat markup: no other file sets the stat figure size or its own stat value classes', () => {
    expect(Object.keys(sources).length).toBeGreaterThan(50);
    const offenders = Object.entries(sources)
      .filter(([path]) => !own(path) && !path.endsWith('.test.tsx'))
      .filter(([, source]) => /--fs-stat|--lh-stat|className="[^"]*\b(stat-v|stat-l|ov-stat|queue-stat|tile \.v)\b/.test(source))
      .map(([path]) => path);
    expect(offenders).toEqual([]);
  });
});
