/** Every string the transcript shows. Turn text goes through UntrustedText. */
export const transcriptMessages = {
  removed: '(removed)',
  /** A final the caller cut into: the text ends where the audio ended; the unspoken rest is never shown. */
  stoppedHere: 'Stopped here: the caller spoke',
  sources: 'Sources cited',
  /** In-progress tags: one word each, so a line still being said is never marked by colour alone. */
  speaking: 'Speaking',
  hearing: 'Hearing',
  paused: 'Paused',
  held: '(number being heard)',
  callerSpeaking: 'Caller is speaking. Words appear when they pause.',
  reconnecting: (at: string | null) => (at === null ? 'Reconnecting.' : `Reconnecting. Showing lines up to ${at}.`),
  transcriptLabel: 'Call transcript',
  noTranscript: 'No transcript yet',
  newTurns: (n: number) => `${String(n)} new ${n === 1 ? 'turn' : 'turns'}`,
  callerSaid: 'Caller said',
  personSaid: 'A staff member said',
  agentWrote: 'Written by the AI',
  systemSaid: 'System message',
  who: { caller: 'Caller', agent: 'AI', person: 'person', other: 'other', system: 'System', unknown: 'Unknown' },
} as const;
