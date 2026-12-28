/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** "full" routes every screen; anything else builds the Phase-I review scope. */
  readonly VITE_SCOPE?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
