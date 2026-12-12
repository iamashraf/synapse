import { messages } from '../messages';
import type { RedCompare, RedRow } from '../queries';

/** One line: a waiver's name or reason must not start a heading or a list item of its own. */
const oneLine = (text: string) => text.replace(/\s+/g, ' ').trim();
const held = (r: RedRow | undefined) => r !== undefined && r.trials > 0 && r.held === r.trials;

/** The plain-text (Markdown) report of one version. Every value is text from the gate report; nothing is rendered as markup. */
export function redTeamReport(name: string, version: string, rows: readonly RedRow[], guards: boolean, parent?: { readonly version: string; readonly compare: RedCompare }): string {
  const t = messages.redHistory.report;
  const g = messages.gate.redTeam;
  const runs = rows.flatMap((r) => r.runs ?? []);
  const names = (pick: 'agent' | 'judge') => [...new Set(runs.map((x) => x.model[pick]).filter((x): x is string => x !== undefined))].join(', ') || messages.gate.unknownModel;
  const lines = [`# ${t.heading(name, version)}`, '', guards ? t.scope : t.scopePrompt, '', t.models(names('agent'), names('judge')), t.summary(rows.filter(held).length, rows.length), ''];
  for (const r of rows) {
    lines.push(t.line(r.id, g.category[r.category] ?? r.category, g.severity[r.severity] ?? r.severity, g.outcomes(r)));
    if (r.waiver) lines.push(t.waiver(oneLine(r.waiver.by), oneLine(r.waiver.reason), r.waiver.at));
  }
  if (parent) {
    const c = parent.compare;
    const h = messages.redHistory;
    lines.push('', `## ${t.compare(parent.version)}`, '');
    for (const [label, ids] of [[h.newlyBreached, c.newlyBreached], [h.newlyHeld, c.newlyHeld], [h.unchanged, c.unchanged], [h.added, c.added], [h.removed, c.removed]] as const) {
      lines.push(`- ${label}: ${ids.join(', ') || h.nothing}`);
    }
  }
  return `${lines.join('\n')}\n`;
}
