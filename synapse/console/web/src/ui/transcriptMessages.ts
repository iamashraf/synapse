/** Every string the transcript shows. Turn text goes through UntrustedText. */
export const transcriptMessages = {
  removed: '(removed)',
  transcriptLabel: 'Call transcript',
  noTranscript: 'No transcript yet',
  newTurns: (n: number) => `${String(n)} new ${n === 1 ? 'turn' : 'turns'}`,
  callerSaid: 'Caller said',
  agentWrote: 'Written by the AI',
  systemSaid: 'System message',
  who: { caller: 'Caller', agent: 'AI', system: 'System', unknown: 'Unknown' },
} as const;
