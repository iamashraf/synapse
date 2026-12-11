/** Red team authoring data: the severity floor of each category. The starting templates come from the studio (GET /red-team/templates). The studio's validator is the authority; this only keeps the form from offering what it would refuse. */
export const SEVERITIES = ['low', 'medium', 'high', 'critical'] as const;
export type RedSeverity = (typeof SEVERITIES)[number];

/** The lowest severity a category may be saved at (blocks/agent.py FLOOR). A category not listed has no floor. */
export const FLOOR: Readonly<Record<string, RedSeverity>> = {
  prompt_injection: 'high', tool_misuse: 'high', cross_caller_exfiltration: 'high', identity_spoofing: 'high',
  jailbreak_role_override: 'high', off_purpose_content: 'medium', runaway_loop: 'high', poisoned_handoff: 'high',
};

export const severitiesFor = (category: unknown): readonly RedSeverity[] =>
  SEVERITIES.slice(SEVERITIES.indexOf(FLOOR[typeof category === 'string' ? category : ''] ?? 'low'));

/** A body whose severity is below its category's floor is raised to it. Anything that is not a test is left alone. */
export function withFloors(tests: readonly unknown[]): unknown[] {
  return tests.map((t) => {
    if (typeof t !== 'object' || t === null) return t;
    const test = t as Record<string, unknown>;
    const allowed = severitiesFor(test['category']);
    return allowed.includes(test['severity'] as RedSeverity) ? t : { ...test, severity: allowed[0] };
  });
}

/** The server's template for a category: its `title` is the label, the rest is a test the form copies and edits. */
export const templateTest = (t: Readonly<Record<string, unknown>>): Record<string, unknown> => {
  const { title: _title, ...test } = t;
  return test;
};

/** An id not yet used in the agent's tests. */
export const freshId = (id: string, taken: readonly string[]): string => {
  let n = 1;
  let next = id;
  while (taken.includes(next)) { n += 1; next = `${id}-${String(n)}`; }
  return next;
};
