/** The shape of public/manifest.json, written by scripts/build-manifest.ts. Times are seconds. */
export interface Cue { id: string; text: string; start: number; end: number }
export interface Chapter { title: string; start: number }
export interface Demo {
  slug: string;
  title: string;
  promise: string;
  area: string;
  duration: number | null;
  durationSource: 'ffprobe' | 'readme' | null;
  /** Relative to the page: <slug>/<slug>-demo.mp4 (media/ first in dist/); null when no video is recorded. */
  video: string | null;
  chapters: Chapter[];
  captions: Cue[];
  /** 'cue': times from narration.json. 'estimated': spread over the video by text length. */
  captionTiming: 'cue' | 'estimated' | 'none';
  guide: string;
}
export interface Manifest {
  /** sha256 of the files the manifest is built from (scripts/fingerprint.ts), for the staleness guard. */
  inputs: string;
  areas: string[];
  demos: Demo[];
}

declare global {
  /** DEMO_REVIEW is set only by the local review server (review/server.ts), never by demos/index.html. */
  interface Window { DEMO_MANIFEST?: Manifest; DEMO_REVIEW?: boolean }
}
