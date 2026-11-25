export const FORBIDDEN: readonly string[];
export function scanEntries(entries: readonly { file: string; text: string }[]): string[];
export const HEADER_ONLY: readonly string[];
export function cspDrift(header: string, meta: string): string[];
export function fontLicenceProblems(files: readonly string[]): string[];
