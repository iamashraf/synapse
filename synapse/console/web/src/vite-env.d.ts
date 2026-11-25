/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** "1" serves the whole API from typed fixtures. See README. */
  readonly VITE_FIXTURES?: string;
  /** Fixture dev server only: an ISO time used as "now" for fixture data (deterministic screenshots). */
  readonly VITE_FIXTURE_NOW?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
