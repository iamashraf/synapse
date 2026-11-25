// The only Node API the fixture staleness test uses: the project has no @types/node.
declare module 'node:child_process' {
  export function execFileSync(file: string, args: readonly string[], options: { readonly cwd: string; readonly encoding: 'utf8' }): string;
}
