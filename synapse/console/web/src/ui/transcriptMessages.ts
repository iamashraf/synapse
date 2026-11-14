/** Every string the transcript shows. Turn text goes through UntrustedText. */
export const transcriptMessages = {
  removed: '(removed)',
  interrupted: 'interrupted',
  transcriptLabel: 'Call transcript',
  noTranscript: 'No transcript yet',
  newTurns: (n: number) => `${String(n)} new ${n === 1 ? 'turn' : 'turns'}`,
  callerSaid: 'Caller said',
  personSaid: 'A staff member said',
  agentWrote: 'Written by the AI',
  systemSaid: 'System message',
  who: { caller: 'Caller', agent: 'AI', person: 'person', other: 'other', system: 'System', unknown: 'Unknown' },
} as const;
