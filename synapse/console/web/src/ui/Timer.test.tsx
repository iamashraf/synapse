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
});
