/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** "1" serves the whole API from typed fixtures. See README. */
  readonly VITE_FIXTURES?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
