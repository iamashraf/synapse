// Pure functions behind build-manifest.ts.

/** "build-a-flow-by-voice.mp4" reads "Build a flow by voice". */
export function titleFromFile(file: string): string {
  const words = file.replace(/\.mp4$/, '').replace(/-+/g, ' ').trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}
