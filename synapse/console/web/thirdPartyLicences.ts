import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { Plugin } from 'vite';

interface LockEntry { readonly version?: string; readonly license?: string; readonly dev?: boolean; readonly devOptional?: boolean; readonly peer?: boolean }

/** Pure: "name version" for every package the browser build can contain (not dev-only, not an unmet peer), sorted. */
export function runtimePackages(lock: { readonly packages: Readonly<Record<string, LockEntry>> }): { name: string; path: string; entry: LockEntry }[] {
  return Object.entries(lock.packages)
    .filter(([path, e]) => path.startsWith('node_modules/') && e.dev !== true && e.devOptional !== true && e.peer !== true)
    .map(([path, entry]) => ({ name: path.slice(path.lastIndexOf('node_modules/') + 'node_modules/'.length), path, entry }))
    .sort((a, b) => a.name.localeCompare(b.name));
}

/** MIT, Apache-2.0 and friends ask that the notice travel with every copy: emit dist/THIRD_PARTY_LICENSES.txt from the lockfile's runtime packages. */
export function thirdPartyLicences(root = new URL('.', import.meta.url).pathname): Plugin {
  return {
    name: 'synapse-third-party-licences',
    apply: 'build',
    generateBundle() {
      const lock = JSON.parse(readFileSync(join(root, 'package-lock.json'), 'utf8')) as { packages: Record<string, LockEntry> };
      const parts = runtimePackages(lock).map(({ name, path, entry }) => {
        const dir = join(root, path);
        const file = existsSync(dir) ? readdirSync(dir).find((f) => /^licen[cs]e/i.test(f)) : undefined;
        const text = file === undefined ? `(no licence file in the package; package.json says ${entry.license ?? 'nothing'})` : readFileSync(join(dir, file), 'utf8').trim();
        return `${name} ${entry.version ?? ''} (${entry.license ?? 'unknown'})\n${'-'.repeat(72)}\n${text}\n`;
      });
      this.emitFile({ type: 'asset', fileName: 'THIRD_PARTY_LICENSES.txt', source: `Third-party packages bundled in the Synapse console, with their licence texts.\n\n${parts.join('\n')}` });
    },
  };
}
