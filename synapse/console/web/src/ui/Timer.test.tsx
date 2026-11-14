import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Timer, formatDuration } from './Timer';

afterEach(() => {
  vi.useRealTimers();
});

describe('formatDuration', () => {
  it('uses mm:ss under an hour and h:mm:ss over', () => {
    expect(formatDuration(0)).toBe('00:00');
    expect(formatDuration(252)).toBe('04:12');
    expect(formatDuration(3599)).toBe('59:59');
    expect(formatDuration(3852)).toBe('1:04:12');
  });

  it('never goes negative', () => {
    expect(formatDuration(-5)).toBe('00:00');
  });
});

describe('Timer', () => {
  it('shows a fixed duration as a time element', () => {
    render(<Timer seconds={252} />);
    const time = screen.getByText('04:12');
    expect(time.tagName).toBe('TIME');
    expect(time.getAttribute('datetime')).toBe('PT252S');
  });

  it('counts up every second', () => {
    vi.useFakeTimers();
    let clock = 1_000_000;
    render(<Timer since={clock} now={() => clock} />);
    expect(screen.getByText('00:00')).toBeTruthy();
    act(() => {
      clock += 5000;
      vi.advanceTimersByTime(5000);
    });
    expect(screen.getByText('00:05')).toBeTruthy();
  });

  it('runs one interval for many timers and clears it when the last one goes', () => {
    vi.useFakeTimers();
    const view = render(<><Timer since={0} now={() => 0} /><Timer since={0} now={() => 0} /><Timer since={0} now={() => 0} /></>);
    expect(vi.getTimerCount()).toBe(1);
    view.unmount();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('holds its value while frozen and catches up when released', () => {
    vi.useFakeTimers();
    let clock = 0;
    const now = () => clock;
    const view = render(<Timer since={0} now={now} frozen />);
    act(() => {
      clock += 5000;
      vi.advanceTimersByTime(5000);
    });
    expect(screen.getByText('00:00')).toBeTruthy();
    expect(vi.getTimerCount()).toBe(0);
    view.rerender(<Timer since={0} now={now} />);
    act(() => {
      clock += 1000;
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByText('00:06')).toBeTruthy();
  });
});
