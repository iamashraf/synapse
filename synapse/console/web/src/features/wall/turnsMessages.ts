const count = (n: number) => `${String(n)} ${n === 1 ? 'turn' : 'turns'}`;

/** Every visible string of the Turns panel. No em dashes. */
export const turnsMessages = {
  title: 'Turns',
  label: 'Turn timings',
  loading: 'Loading turn timings',
  empty: 'No timed turns on this call yet',
  forbidden: 'Turn timings are visible to supervisors.',
  errorTitle: 'Turn timings are not available',
  errorBody: 'The timings could not be read. The call itself is not affected.',
  footer: 'Seconds and tokens, measured by the agent worker for each reply. A reply with tool calls makes more than one model request; its model input adds them up, with the share read from the prompt cache. End-of-turn wait: from the caller going quiet to the agent deciding the turn is over; first audio is timed from that decision.',
  columns: {
    time: 'Time',
    endOfTurn: 'End-of-turn wait (s)',
    firstAudio: 'Turn decision to first audio (s)',
    stt: 'Speech to text (s)',
    llm: 'Model first token (s)',
    tts: 'Voice first audio (s)',
    tokens: 'Model input (tokens)',
  },
  tokens: (total: string, cachedPercent: number, written: string | null) =>
    `${total} · ${String(cachedPercent)}% cached${written === null ? '' : ` · ${written} written`}`,
  context: { compacted: 'Context summarised', truncated: 'Context cut' },
  none: '-',
  unknownTime: 'Unknown',
  summary: (turns: number, median: string, slowest: string) => `${count(turns)}. First audio: median ${median} s, slowest ${slowest} s.`,
  summaryNoAudio: (turns: number) => `${count(turns)}. No first audio measured (a chat turn has none).`,
} as const;
