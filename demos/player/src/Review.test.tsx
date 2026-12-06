// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { Review } from './Review.tsx';

const take = (n: number) => ({ slug: 'one', take: n, file: `take-${String(n)}.mp4`, size: 1, duration: 10, lufs: null, recordedAt: '2026-01-01T00:00:00Z', specCommit: null, sha256: 'a'.repeat(64), captions: [], status: 'pending', note: '' });

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it('keeps one player while switching takes', async () => {
  vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('probably');
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({ ok: true, json: () => Promise.resolve({ takes: [take(1), take(2)], checklist: [] }) })));
  const { container } = render(<Review manifest={undefined} />);
  for (const n of [2, 1, 2]) fireEvent.click(await screen.findByRole('button', { name: new RegExp(`^Take ${String(n)}`) }));
  expect(container.querySelectorAll('video')).toHaveLength(1);
});
