import { readFileSync } from 'node:fs';
import type { Plugin } from 'vite';

/** The OFL asks that every copy of the fonts carry the licence: emit it next to the woff2 files in assets/. */
export function plexLicence(): Plugin {
  return {
    name: 'synapse-plex-licence',
    apply: 'build',
    generateBundle() {
      this.emitFile({ type: 'asset', fileName: 'assets/IBM-Plex-LICENSE.txt', source: readFileSync(new URL('./IBM-Plex/LICENSE.txt', import.meta.url)) });
    },
  };
}
