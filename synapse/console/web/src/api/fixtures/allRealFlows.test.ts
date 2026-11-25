import { describe, expect, it } from 'vitest';
import { allRealFlows, realFlowsDigest } from './allRealFlows';

// Every committed flow version, read as text (demo flows are the owner's drafts and are left out).
const files = import.meta.glob(['../../../../../../flows/*/v*.yaml', '!../../../../../../flows/demo_*/**'], { query: '?raw', import: 'default', eager: true });
const named = Object.entries(files).map(([path, text]): [string, string] => [path.replace(/^(\.\.\/)+/, ''), text]);

/** The generator's digest: SHA-256 over `path NUL content NUL`, sorted by path. */
async function digest(entries: readonly (readonly [string, string])[]): Promise<string> {
  const text = [...entries].sort(([a], [b]) => (a < b ? -1 : 1)).map(([path, content]) => `${path}\0${content}\0`).join('');
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return Array.from(new Uint8Array(bytes), (b) => b.toString(16).padStart(2, '0')).join('');
}

describe('allRealFlows.ts', () => {
  it('is not stale: it was generated from the flow files as they are now (run scripts/gen_real_flows.py if this fails)', async () => {
    expect(await digest(named)).toBe(realFlowsDigest);
  });

  it('notices an `on:` map written in another order, and one changed character', async () => {
    const [first, ...rest] = named;
    if (!first) throw new Error('no flow files');
    const swapped = first[1].replace(/on: \{(\w+): (\w+), (\w+): (\w+)/, 'on: {$3: $4, $1: $2');
    expect(swapped).not.toBe(first[1]);
    expect(await digest([[first[0], swapped], ...rest])).not.toBe(realFlowsDigest);
    expect(await digest([[first[0], `${first[1]} `], ...rest])).not.toBe(realFlowsDigest);
  });

  it('has one flow per source file', () => {
    expect(Object.keys(allRealFlows)).toHaveLength(named.length);
  });
});
