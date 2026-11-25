import { execFileSync } from 'node:child_process';
import { describe, expect, it } from 'vitest';
import { allRealFlows, realFlowFiles, realFlowsDigest } from './allRealFlows';

// The flow files on disk (drafts the running stack writes included); which of them count is decided by git, below.
const onDisk = import.meta.glob(['../../../../../../flows/*/v*.yaml', '!../../../../../../flows/demo_*/**'], { query: '?raw', import: 'default', eager: true });
const contents = new Map(Object.entries(onDisk).map(([path, text]): [string, string] => [path.replace(/^(\.\.\/)+/, ''), text]));

/** The flow versions git tracks (demo flows are the owner's drafts and are left out), from `git ls-files` output. */
export const trackedVersions = (lsFiles: string): string[] => lsFiles.split('\n').filter((p) => /^flows\/[^/]+\/v[^/]*\.yaml$/.test(p) && !p.startsWith('flows/demo_')).sort();

/** Why the generated fixture is out of date: a version tracked now that it lacks, or one it has that is no longer tracked. Empty when the sets agree. */
export function setDifferences(tracked: readonly string[], generated: readonly string[]): string[] {
  return [
    ...tracked.filter((p) => !generated.includes(p)).map((p) => `${p} is tracked but not in the fixture`),
    ...generated.filter((p) => !tracked.includes(p)).map((p) => `${p} is in the fixture but not tracked`),
  ];
}

/** The generator's digest: SHA-256 over `path NUL content NUL`, sorted by path. */
async function digest(entries: readonly (readonly [string, string])[]): Promise<string> {
  const text = [...entries].sort(([a], [b]) => (a < b ? -1 : 1)).map(([path, content]) => `${path}\0${content}\0`).join('');
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return Array.from(new Uint8Array(bytes), (b) => b.toString(16).padStart(2, '0')).join('');
}

/** Ask git itself, from the repo root (`git rev-parse --show-toplevel`, so it does not matter which folder of the checkout vitest was started in), so the answer is the tracked set and not whatever lies in the working tree. */
function trackedNow(): string[] {
  try {
    return trackedVersions(execFileSync('git', ['ls-files', 'flows'], { cwd: execFileSync('git', ['rev-parse', '--show-toplevel'], { encoding: 'utf8' }).trim(), encoding: 'utf8' }));
  } catch (error) {
    throw new Error(`git is needed to check that src/api/fixtures/allRealFlows.ts is current, and \`git ls-files flows\` failed. CI must run from a git checkout, not an export: this check is never skipped.`, { cause: error });
  }
}

const generate = 'run `.venv/bin/python synapse/console/web/scripts/gen_real_flows.py` from the repo root';

describe('allRealFlows.ts', () => {
  it(`has exactly the flow versions git tracks (${generate} when one was added, removed or renamed)`, () => {
    expect(setDifferences(trackedNow(), realFlowFiles)).toEqual([]);
  });

  it(`was made from the tracked files as they are now (${generate} when one changed)`, async () => {
    const entries = trackedNow().map((path): [string, string] => [path, contents.get(path) ?? `missing from disk: ${path}`]);
    expect(await digest(entries)).toBe(realFlowsDigest);
  });

  it('is decided by the tracked set in both directions, and an untracked draft changes nothing', () => {
    const tracked = ['flows/a/v001.yaml', 'flows/a/v002.yaml'];
    expect(setDifferences(tracked, tracked)).toEqual([]);
    expect(setDifferences([...tracked, 'flows/b/v001.yaml'], tracked)).toEqual(['flows/b/v001.yaml is tracked but not in the fixture']);
    expect(setDifferences(tracked.slice(0, 1), tracked)).toEqual(['flows/a/v002.yaml is in the fixture but not tracked']);
    // a draft on disk that git does not list is simply not in `tracked`
    expect(trackedVersions('flows/a/v001.yaml\nflows/demo_x/v001.yaml\nflows/registry.json\n')).toEqual(['flows/a/v001.yaml']);
  });

  it('notices an `on:` map written in another order, and one changed character', async () => {
    const entries = trackedNow().map((path): [string, string] => [path, contents.get(path) ?? '']);
    const [first, ...rest] = entries;
    if (!first) throw new Error('no flow files');
    const swapped = first[1].replace(/on: \{(\w+): (\w+), (\w+): (\w+)/, 'on: {$3: $4, $1: $2');
    expect(swapped).not.toBe(first[1]);
    expect(await digest([[first[0], swapped], ...rest])).not.toBe(realFlowsDigest);
    expect(await digest([[first[0], `${first[1]} `], ...rest])).not.toBe(realFlowsDigest);
  });

  it('has one flow per source file', () => {
    expect(Object.keys(allRealFlows)).toHaveLength(realFlowFiles.length);
  });
});
