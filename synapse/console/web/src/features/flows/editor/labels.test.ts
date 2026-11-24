import { describe, expect, it } from 'vitest';
import { fixtureCatalogue as cat } from '@/api/fixtures/data';
import { eventLabel, fieldLabel } from './labels';

describe('fieldLabel', () => {
  it('gives the friendly label, else the raw key', () => {
    expect(fieldLabel('max_turns')).toBe('Turn limit');
    expect(fieldLabel('zz_new')).toBe('zz_new');
  });
});

describe('eventLabel', () => {
  it('labels fixed events and the three patterns, falling back to the raw key', () => {
    expect(eventLabel('timeout', undefined)).toBe('Timed out');
    expect(eventLabel('timeout')).toBe('Timed out');
    expect(eventLabel('confirm_request_freeze', cat)).toBe('Confirm: Request freeze');
    expect(eventLabel('handoff_lost_card', cat)).toBe('Hand off: Lost card');
    expect(eventLabel('choice_card')).toBe('Choice: card');
    expect(eventLabel('confirm_zz', cat)).toBe('Confirm: zz');
    expect(eventLabel('zz')).toBe('zz');
  });
});
