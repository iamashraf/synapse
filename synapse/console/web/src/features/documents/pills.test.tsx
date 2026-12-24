import { render } from '@testing-library/react';
import { expect, it } from 'vitest';
import { iconPaths } from '@/ui/icons';
import { AudiencePill, StatusPill, SyncPill } from './pills';

const path = (ui: React.ReactElement) => render(ui).container.querySelector('path')?.getAttribute('d');

it('the Withdrawn pill has its own icon, not the lock of the Everyone pill', () => {
  const withdrawn = path(<StatusPill status="withdrawn" />);
  const everyone = path(<AudiencePill audience="public" />);
  expect(withdrawn).toBe(iconPaths.x);
  expect(withdrawn).not.toBe(iconPaths.lock);
  expect(withdrawn).not.toBe(everyone);
});

it('the Purged pill shows its date', () => {
  const { container } = render(<StatusPill status="purged" purgedAt="2026-12-23T09:00:00Z" />);
  expect(container.textContent).toBe('Purge requested on 23 Dec 2026');
});

it('a withdrawn document a newer edition replaced reads Superseded, and a plain withdrawal reads Withdrawn', () => {
  expect(render(<StatusPill status="withdrawn" superseded />).container.textContent).toBe('Superseded');
  expect(render(<StatusPill status="withdrawn" />).container.textContent).toBe('Withdrawn');
});

it('the Verified callers audience uses the verified colour and shield, not the locked colour', () => {
  const { container } = render(<AudiencePill audience="verified" />);
  expect(container.querySelector('.pill')?.classList.contains('tone-verified')).toBe(true);
  expect(container.querySelector('path')?.getAttribute('d')).toBe(iconPaths['shield-check']);
});

it('a purged document is not shown as live in the provider', () => {
  expect(render(<SyncPill state="synced" status="purged" />).container.textContent).toBe('Removed');
  expect(render(<SyncPill state="synced" status="approved" />).container.textContent).toBe('In the provider');
});
