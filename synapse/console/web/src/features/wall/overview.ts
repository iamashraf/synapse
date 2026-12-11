/** What one live wall row says, from the call's wall row (call-state's overview.py): the same sources the call story reads. */
import type { CallSummary } from '@/api';
import { timeMs, type IconName, type Tone } from '@/ui';
import { endedReasonText, messages } from './messages';
import { agentName, brief } from './words';
import { storyMessages } from './storyMessages';

export type WallRow = NonNullable<CallSummary['overview']>;
export type StateFilter = 'all' | 'attention' | 'live' | 'ended';
export interface Mark { readonly icon: IconName; readonly text: string; readonly tone: Tone }

const m = messages.overview;
const LEVEL: Readonly<Record<string, number>> = { calm: 0, frustrated: 1, angry: 2, distressed: 2 };
export const moodLevel = (value: string): number => LEVEL[value] ?? 0;
const word = (watcher: 'guard' | 'sentiment' | 'quality', value: string) => storyMessages.values[watcher]?.[value] ?? value;

/** The caller's mood over the call in one word or two, and its tone; null before any caller line was judged. */
export function trend(mood: readonly string[], live: boolean): { readonly text: string; readonly tone: Tone } | null {
  const last = mood.at(-1);
  if (last === undefined) return null;
  const level = moodLevel(last);
  if (level === 2) return { text: live ? m.mood.now(word('sentiment', last)) : m.mood.got(word('sentiment', last).toLowerCase()), tone: 'danger' };
  if (level === 1) return { text: word('sentiment', last), tone: 'warning' };
  return { text: mood.some((v) => moodLevel(v) > 0) ? m.mood.calmedDown : m.mood.calm, tone: 'verified' };
}

/** Why the row is on top, in a few words: the first reason the console gave. */
export function attentionText(row: WallRow): string | null {
  const [why] = row.attention;
  if (why === undefined) return null;
  if (why === 'angry') {
    const run = row.mood.length - (row.mood.findLastIndex((v) => moodLevel(v) < 2) + 1);
    return run > 1 ? m.attention.angryFor(run) : m.attention.angry;
  }
  return m.attention[why];
}

/** The call in one line: the reviewer's gist once it has one, else who has the call (or why it ended) and the newest raised note. */
export function gist(call: CallSummary, row: WallRow): string {
  if (call.state === 'ended' && row.summary !== null && row.summary !== '') return row.summary;
  const agent = row.agents.at(-1);
  const head = call.state === 'ended' ? `${endedReasonText(call.endedReason, call.channel)}.`
    : row.person ? m.gist.person(call.channel === 'chat')
    : agent === undefined ? m.gist.nobody(call.channel === 'chat') : m.gist.agent(agentName(agent), call.channel === 'chat');
  const note = row.note === null ? '' : brief(row.note.reason);
  return note === '' ? head : `${head} ${note}`;
}

/** Only the watcher findings that were raised, worst per watcher. */
export function raised(row: WallRow): Mark[] {
  const { guard, sentiment, quality } = row.worst;
  return [
    ...(guard ? [{ icon: 'shield-alert' as const, text: word('guard', guard.value), tone: guard.value === 'high' ? 'danger' as const : 'warning' as const }] : []),
    ...(sentiment ? [{ icon: 'activity' as const, text: word('sentiment', sentiment.value), tone: moodLevel(sentiment.value) === 2 ? 'danger' as const : 'warning' as const }] : []),
    ...(quality && quality.value !== 'unverifiable' ? [{ icon: 'eye' as const, text: storyMessages.answerShort(word('quality', quality.value)), tone: 'warning' as const }] : []),
  ];
}

/** What the system did because of it: the interventions that landed and a person who took the call. */
export function did(row: WallRow): Mark[] {
  const n = (k: 'coach' | 'flag' | 'lock') => row.interventions[k] ?? 0;
  const times = (text: string, count: number) => (count > 1 ? m.times(text, count) : text);
  return [
    ...(n('lock') > 0 ? [{ icon: 'lock' as const, text: times(storyMessages.interventions.lock.title, n('lock')), tone: 'locked' as const }] : []),
    ...(n('flag') > 0 ? [{ icon: 'flag' as const, text: times(storyMessages.interventions.flag.pill, n('flag')), tone: 'danger' as const }] : []),
    ...(n('coach') > 0 ? [{ icon: 'whisper' as const, text: times(storyMessages.interventions.coach.pill, n('coach')), tone: 'warning' as const }] : []),
    ...(row.person ? [{ icon: 'headset' as const, text: m.person, tone: 'human' as const }] : []),
  ];
}

export const handovers = (row: WallRow): number => Math.max(0, row.agents.length - 1) + (row.person ? 1 : 0);

export function matches(call: CallSummary, state: StateFilter, line: string): boolean {
  if (line !== 'all' && call.line !== line) return false;
  if (state === 'attention') return (call.overview?.attention.length ?? 0) > 0;
  return state === 'all' || call.state === state;
}

/** Needs attention first, then going fine; in each, live calls first, then the newest. */
export function grouped(calls: readonly CallSummary[]): { readonly attention: CallSummary[]; readonly fine: CallSummary[] } {
  const order = (a: CallSummary, b: CallSummary) => Number(b.state === 'live') - Number(a.state === 'live') || (timeMs(b.startedAt) ?? 0) - (timeMs(a.startedAt) ?? 0);
  const sorted = [...calls].sort(order);
  return { attention: sorted.filter((c) => (c.overview?.attention.length ?? 0) > 0), fine: sorted.filter((c) => (c.overview?.attention.length ?? 0) === 0) };
}

export function totals(calls: readonly CallSummary[]) {
  const rows = calls.flatMap((c) => (c.overview == null ? [] : [c.overview]));
  const scores = rows.flatMap((r) => (r.score === null ? [] : [r.score]));
  return {
    live: calls.filter((c) => c.state === 'live').length,
    attention: rows.filter((r) => r.attention.length > 0).length,
    handovers: rows.reduce((n, r) => n + handovers(r), 0),
    coach: rows.reduce((n, r) => n + (r.interventions['coach'] ?? 0), 0),
    scored: scores.length,
    average: scores.length === 0 ? null : scores.reduce((a, b) => a + b, 0) / scores.length,
  };
}
