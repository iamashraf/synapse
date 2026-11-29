import { describe, expect, it } from 'vitest';
import { captionCues, demoAreas, demoOrder, parseNarration, parseTime, readmeChapters, readmeDuration, readmePromise, readmeTitle } from './manifest-lib.ts';

const README = `# demo-x: a sample demo

> Status: recorded 2026-11-28 (rec-b4): take 2, 2:56, 1.8 MB.

One phone call moves between people. Then more happens.

## Chapters

| Time | Chapter | Proof |
|---|---|---|
| 0:00 | Title | card |
| 1:06 | 2 Take the \`transfer\` | x |
| tbd | Later | y |
`;

describe('README parsing', () => {
  it('reads times', () => {
    expect(parseTime('2:56')).toBe(176);
    expect(parseTime('1:02:03')).toBe(3723);
    expect(parseTime('tbd')).toBeNull();
  });
  it('takes the title after "<slug>:" and capitalises it', () => {
    expect(readmeTitle(README, 'demo-x')).toBe('A sample demo');
    expect(readmeTitle('# demo-x\n', 'demo-x')).toBe('Demo x');
  });
  it('takes the first sentence of the first plain paragraph, skipping the status quote', () => {
    expect(readmePromise(README)).toBe('One phone call moves between people.');
  });
  it('falls back to the duration in the status line when there is no ffprobe', () => {
    expect(readmeDuration(README)).toBe(176);
    expect(readmeDuration('# x\n\nNo time here.\n\n## Takes\n\n| 2:20 |')).toBeNull();
  });
  it('finds chapters by header name in any column order and skips rows without a time', () => {
    expect(readmeChapters(README)).toEqual([{ title: 'Title', start: 0 }, { title: '2 Take the transfer', start: 66 }]);
    const swapped = '## What it shows\n\n| Chapter | Proof | Time |\n|---|---|---|\n| Edit | a | 0:12 |\n| Publish | b | 1:14 |\n';
    expect(readmeChapters(swapped)).toEqual([{ title: 'Edit', start: 12 }, { title: 'Publish', start: 74 }]);
  });
});

const DEMO_MD = `# Demos

## Features

### A. Customer journeys

| A1 | [a](one/GUIDE.md), [b](two/GUIDE.md) |

### C. A person takes over

| C1 | [b](two/GUIDE.md) |
| C2 | [b](two/GUIDE.md) |

## Demos

| [two](two/GUIDE.md) | x |
| [one](one/GUIDE.md) | y |

## Recordings
`;

describe('demo.md parsing', () => {
  it('puts a demo in the section that links it most, ties to the earlier one', () => {
    const areas = demoAreas(DEMO_MD);
    expect(areas.get('one')).toBe('Customer journeys');
    expect(areas.get('two')).toBe('A person takes over');
  });
  it('orders demos as the Demos table does', () => {
    expect(demoOrder(DEMO_MD)).toEqual(['two', 'one']);
  });
});

describe('caption cues', () => {
  const lines = parseNarration('[{"id":"a","text":"Short."},{"id":"b","text":"A much longer line of narration here."}]');
  it('spreads lines over the video by text length, back to back, ending at the duration', () => {
    const { cues, timing } = captionCues(lines, 20);
    expect(timing).toBe('estimated');
    expect(cues[0]?.start).toBe(0);
    expect(cues[1]?.start).toBe(cues[0]?.end);
    expect(cues[1]?.end).toBeCloseTo(20, 1);
    expect((cues[1]?.end ?? 0) - (cues[1]?.start ?? 0)).toBeGreaterThan((cues[0]?.end ?? 0) - (cues[0]?.start ?? 0));
  });
  it('uses cue times from narration.json when every line has one', () => {
    const timed = parseNarration('[{"id":"a","text":"x","start":1.5},{"id":"b","text":"y","start":4}]');
    expect(captionCues(timed, 10)).toEqual({ timing: 'cue', cues: [{ id: 'a', text: 'x', start: 1.5, end: 4 }, { id: 'b', text: 'y', start: 4, end: 10 }] });
  });
  it('has no cues without a duration', () => {
    expect(captionCues(lines, null)).toEqual({ cues: [], timing: 'none' });
  });
  it('rejects a malformed narration file', () => {
    expect(() => parseNarration('{"id":"a"}')).toThrow(/not a list/);
    expect(() => parseNarration('[{"id":"a"}]')).toThrow(/id and text/);
  });
});
