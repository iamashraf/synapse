import { describe, expect, it } from 'vitest';
import { aiName, stepText } from './names';

describe('names', () => {
  it('names the AI and the step in plain words', () => {
    expect(aiName('lost-card-agent')).toBe('Lost-card AI');
    expect(aiName('agent')).toBe('Agent AI');
    expect(stepText('ask_card')).toBe('Ask card');
  });
});
