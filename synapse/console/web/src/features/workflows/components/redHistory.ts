import { messages } from '../messages';
import type { RedRow } from '../queries';

const held = (r: RedRow | undefined) => r !== undefined && r.trials > 0 && r.held === r.trials;

/** A version's red team rows against its parent's, by test id. A test the parent never had is new: a changed test is not told apart here. */
export function compareRedTeam(parent: readonly RedRow[], rows: readonly RedRow[]) {
  const before = new Map(parent.map((r) => [r.id, r]));
  const out = { newlyBreached: [] as string[], newlyHeld: [] as string[], unchanged: [] as string[], added: [] as string[] };
  for (const r of rows) {
    const p = before.get(r.id);
    if (p === undefined) out.added.push(r.id);
    else if (held(p) && !held(r)) out.newlyBreached.push(r.id);
    else if (!held(p) && held(r)) out.newlyHeld.push(r.id);
    else out.unchanged.push(r.id);
  }
  return out;
}

/** The plain-text (Markdown) report of one version. Every value is text from the gate report; nothing is rendered as markup. */
export function redTeamReport(name: string, version: string, rows: readonly RedRow[], guards: boolean, parent?: { readonly version: string; readonly rows: readonly RedRow[] }): string {
  const t = messages.redHistory.report;
  const g = messages.gate.redTeam;
  const runs = rows.flatMap((r) => r.runs ?? []);
  const names = (pick: 'agent' | 'judge') => [...new Set(runs.map((x) => x.model[pick]).filter((x): x is string => x !== undefined))].join(', ') || messages.gate.unknownModel;
  const lines = [`# ${t.heading(name, version)}`, '', guards ? t.scope : t.scopePrompt, '', t.models(names('agent'), names('judge')), t.summary(rows.filter(held).length, rows.length), ''];
  for (const r of rows) {
    lines.push(t.line(r.id, g.category[r.category] ?? r.category, g.severity[r.severity] ?? r.severity, g.outcomes(r)));
    if (r.waiver) lines.push(t.waiver(r.waiver.by, r.waiver.reason, r.waiver.at));
  }
  if (parent) {
    const c = compareRedTeam(parent.rows, rows);
    const h = messages.redHistory;
    lines.push('', `## ${t.compare(parent.version)}`, '');
    for (const [label, ids] of [[h.newlyBreached, c.newlyBreached], [h.newlyHeld, c.newlyHeld], [h.unchanged, c.unchanged], [h.added, c.added]] as const) {
      lines.push(`- ${label}: ${ids.join(', ') || h.nothing}`);
    }
  }
  return `${lines.join('\n')}\n`;
}
