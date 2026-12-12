import { describe, expect, it } from 'vitest';
import { checkPassword } from './rules';

describe('checkPassword', () => {
  it('counts code points, not UTF-16 units, for the length rule', () => {
    expect(checkPassword('', '😀'.repeat(129)).length).toBe(true);
    expect(checkPassword('', '😀'.repeat(257)).length).toBe(false);
    expect(checkPassword('', 'abc').length).toBe(false);
  });
});
