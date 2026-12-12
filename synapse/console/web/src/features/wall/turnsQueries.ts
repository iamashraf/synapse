import { useQuery } from '@tanstack/react-query';
import { apiQuery, arrayOf, bool, field, literal, nullable, num, object, optional, recordOf, str, type Endpoint, type Parser } from '@/api';

const secondsList = arrayOf(num);
/** A tool argument as the server keeps it: a flag, or a string (this call's handle, or 'withheld'). */
const argValue: Parser<string | boolean> = (value, path) => (typeof value === 'boolean' ? bool(value, path) : str(value, path));

/** Also the timing of an Explain turn (explainQueries). Token counts are absent on a turn with no model request. */
export const turnTiming = object({
  seq: num,
  at: nullable(str),
  endOfTurnS: field('end_of_turn_s', nullable(num)),
  firstAudioS: field('first_audio_s', nullable(num)),
  sttS: field('stt_s', secondsList),
  llmTtftS: field('llm_ttft_s', secondsList),
  ttsTtfbS: field('tts_ttfb_s', secondsList),
  inputTokens: field('input_tokens', optional(num)),
  cacheReadTokens: field('cache_read_tokens', optional(num)),
  cacheCreationTokens: field('cache_creation_tokens', optional(num)),
  outputTokens: field('output_tokens', optional(nullable(num))),
  model: optional(nullable(str)), // the voice model of the turn
  memorySources: field('memory_sources', optional(arrayOf(object({ kind: str, at: nullable(str) })))), // each item read: kind and day saved
  memoryReads: field('memory_reads', optional(nullable(recordOf(num)))), // items memory gave the turn, by kind; never the items
  costUsd: field('cost_usd', optional(num)), // the voice model's cost of the turn; absent when unpriced or not measured
  // each tool run: seconds, connector attempts and outcome, arguments (names, flags and handles; else 'withheld'), a public tool's result
  tools: optional(arrayOf(object({ name: str, s: num, attempts: optional(nullable(num)), args: optional(nullable(recordOf(argValue))), result: optional(nullable(str)), outcome: optional(nullable(str)), from_s: optional(nullable(num)) }))),
});
/** The worker compacted an agent's context (audit row turn.context): summarised, or cut when the summary failed. */
const contextEvent = object({ at: nullable(str), kind: literal('compacted', 'truncated') });
const callTurns = object({ callId: field('call_id', str), items: arrayOf(turnTiming), context: optional(arrayOf(contextEvent)) });
export type CallTurns = ReturnType<typeof callTurns>;
export type TurnTiming = CallTurns['items'][number];
export type ContextEvent = NonNullable<CallTurns['context']>[number];

export const callTurnsEndpoint: Endpoint<'/api/calls/{id}/turns', never, CallTurns> = {
  key: 'callTurns', method: 'GET', path: '/api/calls/{id}/turns', parse: callTurns,
};

/** As the actions panel: a live call refetches every 30 s (the first load of a session writes one audit row), an ended call is read once. A focus change does not refetch: each read verifies the whole audit chain. */
export const useCallTurns = (id: string, live: boolean) =>
  useQuery({ ...apiQuery(callTurnsEndpoint, { params: { id } }), refetchInterval: live ? 30000 : false, refetchOnWindowFocus: false });
