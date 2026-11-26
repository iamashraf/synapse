export const FORBIDDEN: readonly string[];
export function scanEntries(entries: readonly { file: string; text: string }[]): string[];
export const HEADER_ONLY: readonly string[];
export function cspDrift(header: string, meta: string): string[];
export function fontLicenceProblems(files: readonly string[]): string[];
export const INITIAL_GZIP_BASELINE: number;
export const INITIAL_GZIP_CEILING: number;
export function initialScripts(html: string): string[];
export function budgetProblems(bytes: number, ceiling?: number): string[];
