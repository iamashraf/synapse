/** The call story, built only from recorded events: one step per agent reply, then "ended" and "review" once the call is over. */
import type { CallDetail } from '@/api';
import { formatClock, formatVersion, timeMs, type IconName, type Tone } from '@/ui';
import { agentName, brief, plain } from './words';
import { explainMessages } from './explainMessages';
import type { CallExplain, Decision, ExplainTurn, Intervention, PostCallReview, Signal } from './explainQueries';
import { endedReasonText } from './messages';
import { storyMessages as m } from './storyMessages';

type Line = CallDetail['transcript'][number];
export type Row = readonly [string, string];
export type Watcher = 'guard' | 'sentiment' | 'quality';

export interface Said {
  readonly who: Line['who'];
  readonly agent: string | null;
  readonly text: string | null;
  /** A person line: the sign-in name of who said it. */
  readonly person?: string | null;
}
export interface Finding {
  readonly watcher: Watcher;
  readonly line: number;
  readonly value: string;
  /** The raw code behind `value`, which is a translated label. */
  readonly code: string;
  readonly raised: boolean;
  /** false: the watcher did not run on this line, so it is not counted. */
  readonly ran: boolean;
  /** true: a stored result backs `value`. false: only "it ran" is recorded (an older backend). */
  readonly known: boolean;
  readonly tone: Tone | null;
  readonly reason: string;
  readonly rows: readonly Row[];
  readonly history: readonly { readonly value: string; readonly reason: string; readonly at: string | null }[];
}
export interface Act {
  readonly title: string;
  readonly text: string;
  readonly icon: IconName;
  readonly tone: Tone | null;
  /** Set only for what the system really did: shown on the blueprint. */
  readonly pill: string | null;
  readonly kind: 'coach' | 'flag' | 'lock' | 'handover' | 'other';
  readonly quiet: boolean;
  readonly rows: readonly Row[];
}
export interface Step {
  readonly key: string;
  readonly kind: 'turn' | 'ended' | 'review';
  readonly title: string;
  readonly sentence: string;
  readonly at: string | null;
  readonly icon: IconName;
  readonly tone: Tone | null;
  readonly agent: string | null;
  readonly version: string | null;
  readonly said: readonly Said[];
  readonly findings: readonly Finding[];
  readonly acts: readonly Act[];
  readonly mood: string | null;
}
export interface Count {
  readonly key: 'handovers' | 'checks' | 'coach' | 'flags' | 'score';
  readonly value: string;
  readonly label: string;
  readonly tone: Tone | null;
  /** The first related step, or null when there is none. */
  readonly target: string | null;
}
export interface Story {
  readonly steps: readonly Step[];
  readonly gist: string;
  readonly counts: readonly Count[];
  readonly review: PostCallReview | null;
}

export { agentName, brief, plain } from './words';
const unique = (values: readonly string[]) => [...new Set(values)];
const clock = (at: string | null | undefined): Row[] => (at == null || timeMs(at) === null ? [] : [[m.evidence.at, formatClock(at)]]);

export function callLength(call: CallDetail): string | null {
  const from = timeMs(call.startedAt);
  const to = timeMs(call.endedAt) ?? timeMs(call.stepEnteredAt);
  if (from === null || to === null || to < from) return null;
  const s = Math.round((to - from) / 1000);
  return m.length(Math.floor(s / 60), s % 60);
}

const RAISED: Readonly<Record<string, Tone>> = { low: 'warning', medium: 'warning', high: 'danger', frustrated: 'warning', angry: 'danger', distressed: 'danger', weak: 'warning' };

function findingOf(watcher: Watcher, last: Signal, history: readonly Signal[], turn: ExplainTurn | null): Finding {
  const line = last.turn;
  const word = (v: string) => (v === 'error' ? m.checkFailed : (m.values[watcher]?.[v] ?? plain(v)));
  const tone = RAISED[last.value] ?? null;
  // "Could not be checked" is neither a failure nor a pass: it is not raised, and it never counts toward "all fine".
  const checked = last.value !== 'unverifiable';
  const tools = watcher === 'quality' ? (turn?.quality?.tools ?? []) : [];
  return {
    watcher, line, value: word(last.value), code: last.value, raised: tone !== null, ran: last.value !== 'error', known: checked, tone, reason: last.reason,
    rows: [
      [m.evidence.watcher, m.watcherAgents[watcher]],
      [m.evidence.judged, watcher === 'quality' ? m.evidence.agentLine(line) : m.evidence.callerLine(line)],
      [m.evidence.recorded, m.evidence.kinds.signal],
      ...(last.by == null ? [] : [[m.evidence.by, m.evidence.bys[last.by] ?? last.by] as Row]),
      ...clock(last.at),
      ...tools.map((t): Row => [m.evidence.tool(t.name), t.result]),
    ],
    history: history.map((s) => ({ value: word(s.value), reason: s.reason, at: s.at })),
  };
}

/** No signal for this line (an older backend): what the reply record alone can say. */
function observedFinding(turn: ExplainTurn, watcher: Watcher, line: number, status: string): Finding {
  const ran = status === 'ok' || status === 'ok_stronger';
  const quality = watcher === 'quality' ? (turn.quality ?? null) : null;
  const value = quality !== null ? (m.values['quality']?.[quality.value] ?? quality.value) : ran ? m.checked : m.notChecked;
  const tone = quality?.value === 'weak' ? 'warning' : null;
  return {
    watcher, line, value, code: quality?.value ?? status, raised: tone !== null, ran, known: quality !== null && quality.value !== 'unverifiable', tone,
    reason: quality?.reason ?? (ran ? m.notRecorded : (explainMessages.observers.statuses[status] ?? plain(status))),
    rows: [
      [m.evidence.watcher, m.watcherAgents[watcher]],
      [m.evidence.judged, watcher === 'quality' ? m.evidence.agentLine(line) : m.evidence.callerLine(line)],
      [m.evidence.recorded, m.evidence.kinds.turn],
      ...(quality?.tools ?? []).map((t): Row => [m.evidence.tool(t.name), t.result]),
    ],
    history: [],
  };
}

const decisionName = (d: Decision) => explainMessages.actions[d.action] ?? plain(d.action);

function decisionActs(d: Decision): Act[] {
  const rows: Row[] = [
    [m.evidence.recorded, m.evidence.kinds.decision],
    ...(d.outcome === null ? [] : [[m.evidence.outcome, plain(d.outcome)] as Row]),
    ...(d.reason === null ? [] : [[m.evidence.reason, plain(d.reason)] as Row]),
    ...(d.rules.length === 0 ? [] : [[m.evidence.rules, d.rules.map(plain).join(', ')] as Row]),
    ...(d.by == null ? [] : [[m.evidence.by, explainMessages.actor(d.by, d.byKind, d.version)] as Row]),
    ...clock(d.at),
  ];
  const base = { kind: 'other' as const, quiet: false, pill: null, rows };
  if (d.action === 'handoff' && d.outcome === 'allowed') {
    const why = d.routeReason == null ? null : (m.routeReasons[d.routeReason] ?? m.routeReasons['other'] ?? null);
    return [{ ...base, kind: 'handover', pill: m.handedOver, icon: 'arrow-right', tone: 'ai', title: m.handedTitle(agentName(d.reason ?? '')), text: why === null ? m.noWhy : m.why(why) }];
  }
  if (d.action === 'staff.escalation_accept' && d.outcome === 'ok') {
    return [{ ...base, kind: 'handover', pill: m.handedOver, icon: 'arrow-right', tone: 'ai', title: m.titles.person, text: m.sentences.person }];
  }
  if (d.outcome === 'refused') {
    return [{ ...base, icon: 'shield-alert', tone: 'warning', title: m.refused(plain(d.action)), text: d.reason === null ? m.noWhy : plain(d.reason) }];
  }
  if (d.action === 'handoff' || d.action === 'joined') return [];
  return [{ ...base, icon: 'check', tone: null, title: decisionName(d), text: d.action === 'tool.event' && d.outcome === 'over_limit' ? (explainMessages.stops['over_limit'] ?? '') : d.reason === null ? m.noWhy : plain(d.reason) }];
}

function turnActs(turn: ExplainTurn): Act[] {
  const worker = turn.worker.map((w): Act => {
    const what = w.tool === null ? (explainMessages.workerActions[w.action] ?? plain(w.action)) : plain(w.tool);
    return {
      kind: 'other', quiet: false, pill: null, icon: w.outcome === 'success' ? 'check' : 'alert', tone: w.outcome === 'success' ? null : 'warning',
      title: w.outcome === 'refused' ? m.refused(what) : w.outcome === 'error' ? m.failed(what) : w.tool === null ? what : m.used(what),
      text: w.by != null && explainMessages.stops[w.reason ?? ''] !== undefined ? (explainMessages.stops[w.reason ?? ''] ?? '') : w.reason === null ? '' : plain(w.reason),
      rows: [[m.evidence.recorded, m.evidence.kinds.worker], ...(w.by == null ? [] : [[m.evidence.by, explainMessages.actor(w.by, w.byKind, null)] as Row]), ...clock(w.at)],
    };
  });
  const g = turn.grounding;
  const search: Act[] = g === null ? [] : [{
    kind: 'other', quiet: false, pill: null, icon: 'search', tone: null, title: m.searched,
    text: g.sources.length === 0 ? m.foundNothing : unique(g.sources.map((s) => s.headingPath)).join('; '),
    rows: [
      [m.evidence.recorded, m.evidence.kinds.turn],
      ...(g.gateScore === null ? [] : [[m.evidence.score, g.gateScore.toFixed(2)] as Row]),
      ...g.sources.map((s): Row => [m.evidence.source, s.document]),
    ],
  }];
  const cut: Act[] = turn.cut === true ? [{ kind: 'other', quiet: false, pill: null, icon: 'alert', tone: 'warning', title: m.cut, text: m.cutText, rows: [[m.evidence.recorded, m.evidence.kinds.turn]] }] : [];
  return [...turn.decisions.flatMap(decisionActs), ...search, ...worker, ...cut];
}

function interventionAct(i: Intervention, reason: string | undefined): Act {
  const kind = i.kind === 'unknown' ? 'flag' : i.kind; // a kind this console does not know is shown as a flag for a person
  return {
    kind, quiet: false, pill: m.interventions[kind].pill, icon: kind === 'coach' ? 'whisper' : kind === 'flag' ? 'flag' : 'lock',
    tone: kind === 'coach' ? 'warning' : kind === 'flag' ? 'danger' : 'locked', title: m.interventions[kind].title,
    text: reason ?? (i.code === null ? '' : plain(i.code)),
    rows: [
      [m.evidence.recorded, m.evidence.kinds.intervention],
      [m.evidence.by, m.evidence.bys[i.source] ?? i.source],
      ...(i.code === null ? [] : [[m.evidence.code, i.code] as Row]),
      ...clock(i.at),
    ],
  };
}

/** A supervisor result that did not turn into an applied intervention. */
function supervisorAct(s: Signal): Act {
  const title = s.value === 'none' ? m.coachNotNeeded(s.reason) : s.value === 'error' ? m.supervisorFailed
    : s.sent === false ? (m.proposed[s.value] ?? plain(s.value)) : (m.suggested[s.value] ?? plain(s.value));
  return {
    kind: 'other', quiet: s.value === 'none', pill: null, icon: s.value === 'error' ? 'alert' : 'eye', tone: null, title,
    text: s.value === 'none' ? '' : s.reason,
    rows: [
      [m.evidence.recorded, m.evidence.kinds.signal],
      ...(s.by == null ? [] : [[m.evidence.by, m.evidence.bys[s.by] ?? s.by] as Row]),
      ...(s.code == null ? [] : [[m.evidence.code, s.code] as Row]),
      ...clock(s.at),
    ],
  };
}

interface Slot {
  readonly turn: ExplainTurn | null;
  readonly signals: Signal[];
  readonly interventions: Intervention[];
  readonly decisions: Decision[];
}
const slot = (turn: ExplainTurn | null): Slot => ({ turn, signals: [], interventions: [], decisions: [] });

export function buildStory(detail: CallDetail, explain: CallExplain, liveTurns?: Readonly<CallDetail['transcript']>): Story {
  const ended = detail.state === 'ended';
  const lines = liveTurns ?? detail.transcript;
  const text = new Map(lines.flatMap((l) => (l.seq === undefined ? [] : [[l.seq, l] as const])));
  const turns = explain.turns.filter((t): t is ExplainTurn & { seq: number } => t.seq !== null);
  const slots = turns.map(slot);
  const end = slot(null);
  // Where a record with no reply of its own lands: the end step, or the newest reply while the call is open.
  const rest = ended ? end : (slots.at(-1) ?? end);
  const forLine = (line: number): Slot =>
    slots.find((s) => (s.turn?.heard?.includes(line) ?? false) || s.turn?.seq === line) ?? slots.find((s) => (s.turn?.seq ?? -1) > line) ?? rest;
  for (const s of [...(explain.signals ?? [])].sort((a, b) => a.seq - b.seq)) forLine(s.turn).signals.push(s);
  for (const i of explain.interventions ?? []) {
    const at = timeMs(i.at);
    const byTime = at === null ? undefined : [...slots].reverse().find((s) => (timeMs(s.turn?.at ?? null) ?? Infinity) <= at);
    (i.turn !== null ? forLine(i.turn) : (byTime ?? rest)).interventions.push(i);
  }
  for (const t of explain.turns.filter((x) => x.seq === null)) {
    for (const d of t.decisions) (d.turn == null ? rest : forLine(d.turn)).decisions.push(d);
  }
  const answered = new Set(turns.flatMap((t) => [t.seq, ...(t.heard ?? []), ...(t.people ?? []).map((p) => p.seq)]));
  const unanswered = lines.flatMap((l) => ((l.who === 'caller' || l.who === 'person') && l.seq !== undefined && !answered.has(l.seq) && l.seq > (turns.at(-1)?.seq ?? -1) ? [l.seq] : []));
  const said = (seq: number, fallback: Said['who'], agent: string | null): Said => {
    const l = text.get(seq);
    const who = l?.who ?? fallback;
    return { who, agent: who === 'agent' ? agent : null, text: l?.text ?? null, person: who === 'person' ? (l?.person ?? null) : null };
  };

  const findingsOf = (s: Slot): Finding[] => {
    // The greeting answers nothing, so no answer check shows on it (older calls were judged on it).
    const opening = s.turn?.seq != null && !lines.some((l) => l.who === 'caller' && l.seq !== undefined && l.seq < (s.turn?.seq ?? 0));
    const groups = new Map<string, { watcher: Watcher; last: Signal; all: Signal[] }>();
    for (const sig of s.signals) {
      if (sig.name === 'supervisor' || sig.name === 'unknown' || (opening && sig.name === 'quality')) continue;
      const key = `${sig.name}:${String(sig.turn)}`;
      groups.set(key, { watcher: sig.name, last: sig, all: [...(groups.get(key)?.all ?? []), sig] });
    }
    const fromSignals = [...groups.values()].map((g) => findingOf(g.watcher, g.last, g.all, s.turn));
    const t = s.turn;
    const fromRecord = t === null ? [] : (t.observed ?? []).flatMap((o) => o.observer === 'unknown' || (opening && o.observer === 'quality') || groups.has(`${o.observer}:${String(o.seq)}`) ? [] : [observedFinding(t, o.observer, o.seq, o.status)]);
    if (!opening && t?.quality != null && t.seq !== null && !groups.has(`quality:${String(t.seq)}`) && !fromRecord.some((f) => f.watcher === 'quality')) fromRecord.push(observedFinding(t, 'quality', t.seq, 'ok'));
    const order: Record<Watcher, number> = { guard: 0, sentiment: 1, quality: 2 };
    return [...fromSignals, ...fromRecord].sort((a, b) => order[a.watcher] - order[b.watcher]);
  };
  const actsOf = (s: Slot): Act[] => {
    const supervisor = new Map<number, Signal>();
    for (const sig of s.signals) if (sig.name === 'supervisor') supervisor.set(sig.turn, sig); // newest wins; a line can also keep an applied one
    const used = new Set<Signal>();
    const applied = s.interventions.map((i) => {
      const match = [...s.signals].reverse().find((x) => x.name === 'supervisor' && x.value === i.kind && x.sent !== false && (i.turn === null || x.turn === i.turn));
      if (match) used.add(match);
      return interventionAct(i, match?.reason);
    });
    const others = s.signals.filter((x) => x.name === 'supervisor' && !used.has(x) && (x.sent === false || supervisor.get(x.turn) === x));
    return [...(s.turn === null ? [] : turnActs(s.turn)), ...s.decisions.flatMap(decisionActs), ...applied, ...others.map(supervisorAct)];
  };

  const steps: Step[] = turns.map((turn, index) => {
    const s = slots[index] ?? rest;
    const agent = turn.prompt?.agent == null ? null : agentName(turn.prompt.agent);
    const who = agent ?? m.unknownAgent;
    const findings = findingsOf(s);
    const acts = actsOf(s);
    const heard = [...(turn.heard ?? []), ...(turn.people ?? []).map((p) => p.seq)];
    if (!ended && s === rest) heard.push(...unanswered);
    const handoff = [...turn.decisions, ...s.decisions].find((d) => d.action === 'handoff' && d.outcome === 'allowed');
    const person = [...turn.decisions, ...s.decisions].some((d) => d.action === 'staff.escalation_accept' && d.outcome === 'ok');
    const mood = [...findings].reverse().find((f) => f.watcher === 'sentiment' && f.history.length > 0 && f.ran)?.code.toLowerCase() ?? null;
    const moodReason = [...findings].reverse().find((f) => f.watcher === 'sentiment')?.reason ?? '';
    const risk = findings.find((f) => f.watcher === 'guard' && (f.code === 'medium' || f.code === 'high'));
    const tools = unique([...turn.worker.flatMap((w) => (w.tool === null ? [] : [w.tool])), ...(turn.timing?.tools ?? []).map((r) => r.name)])
      .filter((name) => name !== 'transfer').map((name) => plain(name).toLowerCase());
    const docs = unique((turn.grounding?.sources ?? []).map((x) => x.document));
    const has = (kind: Act['kind']) => acts.some((a) => a.kind === kind && a.pill !== null);

    const [title, sentence, icon, tone]: [string, string, IconName, Tone | null] =
      has('lock') ? [m.titles.lock, m.sentences.lock, 'lock', 'locked']
      : has('flag') ? [m.titles.flag, m.sentences.flag, 'flag', 'danger']
      : handoff ? [m.titles.handover(agentName(handoff.reason ?? '')), m.sentences.handover(handoff.agent == null ? null : agentName(handoff.agent), agentName(handoff.reason ?? ''), handoff.routeReason == null ? null : (m.routeReasons[handoff.routeReason] ?? m.routeReasons['other'] ?? null)), 'arrow-right', 'ai']
      : person ? [m.titles.person, m.sentences.person, 'arrow-right', 'ai']
      : mood === 'angry' || mood === 'distressed' ? [m.titles.mood(mood), m.sentences.mood(mood, brief(moodReason)), 'activity', 'danger']
      : risk ? [m.titles.risk, m.sentences.risk(brief(risk.reason)), 'shield-alert', 'warning']
      : tools.length > 0 ? [m.titles.tool(tools.join(', ')), m.sentences.tool(who, tools.join(', ')), 'check', null]
      : docs.length > 0 ? [m.titles.document(docs.join(', ')), m.sentences.document(docs.join(', ')), 'search', null]
      : turn.grounding !== null ? [m.titles.search, m.sentences.nothingFound, 'search', null]
      : index === 0 && (turn.heard ?? []).length === 0 ? [m.titles.greeting, m.sentences.greeting(who), 'phone', null]
      : [agent === null ? m.titles.reply : m.titles.replied(agent), m.sentences.reply(who), 'message', null];

    return {
      key: `t${String(turn.seq)}`, kind: 'turn', title, sentence, at: turn.at, icon, tone, agent,
      version: turn.prompt?.version == null ? null : formatVersion(turn.prompt.version),
      said: [...heard, turn.seq].sort((a, b) => a - b).map((seq) => said(seq, seq === turn.seq ? 'agent' : 'caller', agent)),
      findings, acts, mood,
    };
  });

  const review = ended ? (explain.review ?? null) : null;
  if (ended) {
    const length = callLength(detail);
    const reason = endedReasonText(detail.endedReason, detail.channel);
    steps.push({
      key: 'ended', kind: 'ended', title: reason, sentence: length === null ? `${reason}.` : `${reason}. ${m.lengthLine(detail.channel === 'chat', length)}`,
      at: detail.endedAt ?? null, icon: 'phone-off', tone: null, agent: null, version: null,
      said: unanswered.map((seq) => said(seq, 'caller', null)), findings: findingsOf(end), acts: actsOf(end), mood: null,
    });
  }
  if (review !== null) {
    steps.push({
      key: 'review', kind: 'review', title: m.titles.review,
      sentence: review.status === 'ok' ? m.sentences.reviewed(review.quality) : m.sentences.notReviewed(m.review.status[review.status] ?? plain(review.status)),
      at: null, icon: 'list', tone: 'ai', agent: null, version: null, said: [], findings: [], acts: [], mood: null,
    });
  }

  const last = [...steps].reverse().find((s) => s.kind !== 'review');
  const gist = review?.status === 'ok' && review.summary !== undefined && review.summary !== '' ? review.summary : (last?.sentence ?? m.empty);

  const first = (match: (s: Step) => boolean) => steps.find(match)?.key ?? null;
  const acts = steps.flatMap((s) => s.acts);
  const applied = (kind: Act['kind']) => acts.filter((a) => a.kind === kind && a.pill !== null).length;
  const findings = steps.flatMap((s) => s.findings).filter((f) => f.ran && f.known);
  const handovers = applied('handover');
  const coach = applied('coach');
  const flags = applied('flag');
  const score = review?.quality;
  const counts: Count[] = [
    { key: 'handovers', value: String(handovers), label: m.counts.handovers(handovers), tone: 'ai', target: first((s) => s.acts.some((a) => a.kind === 'handover')) },
    { key: 'checks', value: m.counts.of(findings.filter((f) => f.raised).length, findings.length), label: m.counts.checks, tone: null, target: first((s) => s.findings.some((f) => f.raised)) },
    { key: 'coach', value: String(coach), label: m.counts.coach(coach), tone: 'warning', target: first((s) => s.acts.some((a) => a.kind === 'coach' && a.pill !== null)) },
    { key: 'flags', value: String(flags), label: m.counts.flags(flags), tone: 'danger', target: first((s) => s.acts.some((a) => a.kind === 'flag' && a.pill !== null)) },
    { key: 'score', value: score === undefined ? m.counts.none : m.counts.outOf(score), label: m.counts.score, tone: 'ai', target: first((s) => s.kind === 'review') },
  ];
  return { steps, gist, counts, review };
}
