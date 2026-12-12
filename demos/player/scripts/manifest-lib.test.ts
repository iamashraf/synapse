import { expect, it } from 'vitest';
import { titleFromFile } from './manifest-lib.ts';

it('reads a title from a kebab-case file name', () => {
  expect(titleFromFile('build-a-flow-by-voice.mp4')).toBe('Build a flow by voice');
  expect(titleFromFile('x.mp4')).toBe('X');
});
