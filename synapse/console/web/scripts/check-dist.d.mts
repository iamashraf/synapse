export const FORBIDDEN: readonly string[];
export function scanEntries(entries: readonly { file: string; text: string }[]): string[];
export const HEADER_ONLY: readonly string[];
export function cspDrift(header: string, meta: string): string[];
export function fontLicenceProblems(files: readonly string[]): string[];
export const ENTRY_GZIP_BASELINE: number;
export const ENTRY_GZIP_CEILING: number;
export function entryScript(html: string): string | undefined;
export function budgetProblems(bytes: number, ceiling?: number): string[];
