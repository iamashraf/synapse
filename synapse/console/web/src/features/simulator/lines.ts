import type { Line } from '@/api';

/** One line the chooser offers. `studio` marks a line put on a number from Studio; `number` is the phone number it answers, if any. */
export type SimLine = Pick<Line, 'id' | 'label' | 'number' | 'flow' | 'version' | 'testOnly'> & { readonly studio?: boolean };

interface StudioRow { readonly id: string; readonly label: string; readonly number: string | null; readonly flow: string; readonly version: string; readonly testOnly: boolean }

/** The checked-in lines, then the studio lines. A studio line whose id a checked-in line already has is dropped: call-state serves the checked-in one. */
export function mergeLines(flows: readonly Line[], studio: readonly StudioRow[]): readonly SimLine[] {
  const taken = new Set(flows.map((l) => l.id));
  return [...flows.map((l) => ({ ...l, studio: false })), ...studio.filter((l) => !taken.has(l.id)).map((l) => ({ ...l, studio: true }))];
}
