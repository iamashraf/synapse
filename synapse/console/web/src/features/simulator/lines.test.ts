import { describe, expect, it } from 'vitest';
import type { Line } from '@/api';
import { mergeLines } from './lines';

const flows = (id: string): Line => ({ id, label: 'Main line', number: '+1 555 0001', flow: 'lost_card', version: 'v004', testOnly: false, boundAt: null, by: null, can: [] });
const studio = (id: string, testOnly: boolean) => ({ id, label: 'Dispute desk', number: '+1 555 0100', flow: 'dispute', version: 'v002', testOnly });

describe('mergeLines', () => {
  it('adds studio lines after the checked-in ones, marked, keeping number and test-only', () => {
    const out = mergeLines([flows('main')], [studio('dispute_desk', false), studio('trial', true)]);
    expect(out.map((l) => [l.id, l.studio, l.testOnly])).toEqual([['main', false, false], ['dispute_desk', true, false], ['trial', true, true]]);
    expect(out[1]?.number).toBe('+1 555 0100');
  });

  it('drops a studio line whose id a checked-in line already holds', () => {
    expect(mergeLines([flows('main')], [studio('main', false)]).map((l) => l.studio)).toEqual([false]);
  });
});
