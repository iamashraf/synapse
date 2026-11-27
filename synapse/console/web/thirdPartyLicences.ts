import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { Plugin } from 'vite';

interface LockEntry { readonly version?: string; readonly license?: string; readonly dev?: boolean; readonly devOptional?: boolean; readonly peer?: boolean; readonly dependencies?: Readonly<Record<string, string>> }

/** Pure: the shipped packages plus everything they depend on in the lockfile (a package may inline its dependencies into its own dist files). */
export function withDependencies(names: Iterable<string>, lock: { readonly packages: Readonly<Record<string, LockEntry>> }): Set<string> {
  const out = new Set<string>();
  const visit = (name: string) => {
    if (out.has(name)) return;
    out.add(name);
    for (const dep of Object.keys(lock.packages[`node_modules/${name}`]?.dependencies ?? {})) visit(dep);
  };
  for (const n of names) visit(n);
  return out;
}

/** Pure: "name version" for every package the browser build can contain (not dev-only, not an unmet peer), sorted. */
export function runtimePackages(lock: { readonly packages: Readonly<Record<string, LockEntry>> }): { name: string; path: string; entry: LockEntry }[] {
  return Object.entries(lock.packages)
    .filter(([path, e]) => path.startsWith('node_modules/') && e.dev !== true && e.devOptional !== true && e.peer !== true)
    .map(([path, entry]) => ({ name: path.slice(path.lastIndexOf('node_modules/') + 'node_modules/'.length), path, entry }))
    .sort((a, b) => a.name.localeCompare(b.name));
}

/** Pure: the npm package names whose files ended up in the bundle, from the chunks' module ids. */
export function bundledPackageNames(moduleIds: readonly string[]): Set<string> {
  const names = new Set<string>();
  for (const id of moduleIds) {
    const m = /.*node_modules\/((?:@[^/]+\/)?[^/]+)/.exec(id.replaceAll('\\', '/'));
    if (m?.[1]) names.add(m[1]);
  }
  return names;
}

/** MIT, Apache-2.0 and friends ask that the notice travel with every copy: emit THIRD_PARTY_LICENSES.txt for the runtime packages this build actually bundles. */
export function thirdPartyLicences(root = new URL('.', import.meta.url).pathname): Plugin {
  return {
    name: 'synapse-third-party-licences',
    apply: 'build',
    generateBundle(_options, bundle) {
      const lock = JSON.parse(readFileSync(join(root, 'package-lock.json'), 'utf8')) as { packages: Record<string, LockEntry> };
      const shipped = withDependencies(bundledPackageNames(Object.values(bundle).flatMap((out) => (out.type === 'chunk' ? out.moduleIds : []))), lock);
      const parts = runtimePackages(lock).filter(({ name }) => shipped.has(name)).map(({ name, path, entry }) => {
        const dir = join(root, path);
        const file = existsSync(dir) ? readdirSync(dir).find((f) => /^licen[cs]e/i.test(f)) : undefined;
        const text = file === undefined ? `(no licence file in the package; package.json says ${entry.license ?? 'nothing'})` : readFileSync(join(dir, file), 'utf8').trim();
        return `${name} ${entry.version ?? ''} (${entry.license ?? 'unknown'})\n${'-'.repeat(72)}\n${text}\n`;
      });
      this.emitFile({ type: 'asset', fileName: 'THIRD_PARTY_LICENSES.txt', source: `Third-party packages bundled in this build, with their licence texts.\n\n${parts.join('\n')}` });
    },
  };
}
