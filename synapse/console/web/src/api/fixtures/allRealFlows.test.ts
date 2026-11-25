import { describe, expect, it } from 'vitest';
import { allRealFlows, realFlowSources } from './allRealFlows';

// Every committed flow version, read as text (demo flows are the owner's drafts and are left out).
const files = import.meta.glob(['../../../../../../flows/*/v*.yaml', '!../../../../../../flows/demo_*/**'], { query: '?raw', import: 'default', eager: true });

const checksum = (text: string) => `${String(text.length)}:${String(Array.from(text).reduce((sum, c) => sum + (c.codePointAt(0) ?? 0), 0) % 4294967296)}`;

describe('allRealFlows.ts', () => {
  it('is not stale: it was generated from the flow files as they are now (run scripts/gen_real_flows.py if this fails)', () => {
    const now = Object.fromEntries(Object.entries(files).map(([path, text]) => [path.replace(/^(\.\.\/)+/, ''), checksum(text)]));
    expect(now).toEqual(realFlowSources);
  });

  it('has one flow per source file', () => {
    expect(Object.keys(allRealFlows)).toHaveLength(Object.keys(realFlowSources).length);
  });
});
