/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** "review" builds the Phase-I review subset; anything else builds the whole application. */
  readonly VITE_SCOPE?: string;
  /** Fixes the data mode at build time: "backend" or "demo". Unset: backend, with the demonstration one explicit step away (src/app/dataMode.ts). */
  readonly VITE_AURALIS_DATA?: string;
  /** Gateway origin, default http://127.0.0.1:8765. */
  readonly VITE_AURALIS_API?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
