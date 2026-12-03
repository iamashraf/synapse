import { useQuery } from '@tanstack/react-query';
import { apiQuery, arrayOf, field, nullable, num, object, str, type Endpoint } from '@/api';

const secondsList = arrayOf(num);
/** Also the timing of an Explain turn (explainQueries). */
export const turnTiming = object({
  seq: num,
  at: nullable(str),
  endOfTurnS: field('end_of_turn_s', nullable(num)),
  firstAudioS: field('first_audio_s', nullable(num)),
  sttS: field('stt_s', secondsList),
  llmTtftS: field('llm_ttft_s', secondsList),
  ttsTtfbS: field('tts_ttfb_s', secondsList),
});
const callTurns = object({ callId: field('call_id', str), items: arrayOf(turnTiming) });
export type CallTurns = ReturnType<typeof callTurns>;
export type TurnTiming = CallTurns['items'][number];

/** Defined here because src/api/endpoints.ts is shared. */
export const callTurnsEndpoint: Endpoint<'/api/calls/{id}/turns', never, CallTurns> = {
  key: 'callTurns', method: 'GET', path: '/api/calls/{id}/turns', parse: callTurns,
};

/** As the actions panel: a live call refetches every 30 s (the first load of a session writes one audit row), an ended call is read once. */
export const useCallTurns = (id: string, live: boolean) =>
  useQuery({ ...apiQuery(callTurnsEndpoint, { params: { id } }), refetchInterval: live ? 30000 : false });
