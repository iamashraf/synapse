// Run by vitest.wire.config.ts only (never by `npm test`): a missing WIRE_DIR or any FAIL fails the run.
import { expect, it } from 'vitest';
import { checkDir } from './wire-check.mjs';

/* global process */
it('the console parsers accept the real gateway output', () => {
  const { lines, failed } = checkDir(process.env.WIRE_DIR);
  process.stdout.write(`\n${lines.join('\n')}\n`);
  expect(failed, 'files failed their parser, see the FAIL lines above').toBe(0);
});
