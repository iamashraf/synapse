import { render } from '@testing-library/react';
import { expect, it } from 'vitest';
import { iconPaths } from '@/ui/icons';
import { AudiencePill, StatusPill } from './pills';

const path = (ui: React.ReactElement) => render(ui).container.querySelector('path')?.getAttribute('d');

it('the Withdrawn pill has its own icon, not the lock of the Everyone pill', () => {
  const withdrawn = path(<StatusPill status="withdrawn" />);
  const everyone = path(<AudiencePill audience="public" />);
  expect(withdrawn).toBe(iconPaths.x);
  expect(withdrawn).not.toBe(iconPaths.lock);
  expect(withdrawn).not.toBe(everyone);
});
