import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

// The workspace route renders ChatPanel and ProposalCard without BuilderScreen: they must pull in their own styles.
describe('builder styles', () => {
  it.each(['components/ChatPanel.tsx', 'components/ProposalCard.tsx'])('%s imports builder.css', (file) => {
    expect(readFileSync(new URL(`../${file}`, import.meta.url), 'utf8')).toMatch(/^import '\.\.\/builder\.css';$/m);
  });
});
