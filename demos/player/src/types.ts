/** The shape of window.DEMO_MANIFEST, written by scripts/build-manifest.ts from the demos/*.mp4 file names. Times are seconds. */
export interface Demo {
  /** Relative to the page: <name>.mp4 next to demos/index.html (media/<name>.mp4 in dist/). */
  file: string;
  /** From the file name: build-a-flow-by-voice.mp4 reads "Build a flow by voice". */
  title: string;
  /** From ffprobe where the build ran; left out without it. */
  duration?: number;
}
export interface Manifest {
  /** sha256 of the demos/*.mp4 files (scripts/fingerprint.ts), for the staleness guard. */
  inputs: string;
  demos: Demo[];
}

/** One staged take, as the local review server (outside the repo) lists it. */
export interface TakeRow {
  slug: string; take: number; file: string; size: number; sha256: string; duration: number | null;
  lufs: number | null; specCommit: string | null; recordedAt: string; status: 'pending' | 'approved' | 'rejected'; note: string;
}

declare global {
  /** DEMO_REVIEW is set only by the local review server, never by demos/index.html. */
  interface Window { DEMO_MANIFEST?: Manifest; DEMO_REVIEW?: boolean }
}
