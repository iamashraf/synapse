import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SkeletonRows } from './Skeleton';
import { EmptyState, ErrorState, ForbiddenNotice, ForbiddenState } from './States';

afterEach(() => {
  vi.useRealTimers();
});

describe('EmptyState', () => {
  it('says what is missing and offers the next action', () => {
    render(
      <EmptyState title="No calls in the last hour" action={<button type="button">Check again</button>}>
        Calls appear here as they start.
      </EmptyState>,
    );
    expect(screen.getByText('No calls in the last hour')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Check again' })).toBeTruthy();
  });
});

describe('ErrorState', () => {
  it('says what failed, offers Retry and a reference, and is an alert', async () => {
    const onRetry = vi.fn();
    render(
      <ErrorState title="Could not load recent calls." onRetry={onRetry} reference="e-7f31c2">
        Your data is unchanged.
      </ErrorState>,
    );
    expect(screen.getByRole('alert').textContent).toContain('Could not load recent calls.');
    expect(screen.getByText('Error ref e-7f31c2')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(onRetry).toHaveBeenCalledOnce();
  });
});

describe('ForbiddenState', () => {
  it('says Not available and why', () => {
    render(<ForbiddenState>Needs the supervisor role.</ForbiddenState>);
    expect(screen.getByText('Not available')).toBeTruthy();
    expect(screen.getByText('Needs the supervisor role.')).toBeTruthy();
  });
});

describe('SkeletonRows', () => {
  it('shows nothing for the first 300 ms, then the layout, with a spoken label', () => {
    vi.useFakeTimers();
    const { container } = render(<SkeletonRows label="Loading recent calls" rows={3} />);
    const status = screen.getByRole('status', { name: 'Loading recent calls' });
    expect(container.querySelectorAll('.skel')).toHaveLength(0);
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(container.querySelectorAll('.skel-row')).toHaveLength(3);
    expect(status.getAttribute('aria-busy')).toBe('true');
  });
});

describe('ForbiddenNotice', () => {
  it('writes the one sentence: what needs whom, who you are, who to ask', () => {
    render(<ForbiddenNotice what="the flows page" needed="a supervisor or an administrator" yours="an agent" />);
    expect(screen.getByRole('status').textContent).toContain(
      'The flows page needs a supervisor or an administrator. You are signed in as an agent. Ask an administrator if you need access.',
    );
  });
  it.each(['an administrator', 'a superuser'])('does not tell %s to ask an administrator', (yours) => {
    render(<ForbiddenNotice what="the live wall page" needed="a supervisor" yours={yours} />);
    expect(screen.getByRole('status').textContent).toMatch(new RegExp(`The live wall page needs a supervisor\\. You are signed in as ${yours}\\.$`));
  });
});
