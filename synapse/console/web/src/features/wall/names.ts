import type { Line } from '@/api';

const words = (raw: string): string => raw.replace(/[_-]/g, ' ').trim();
const capital = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1);

/** 'lost-card-agent' is 'Lost-card AI': strip a trailing "agent" word, add " AI". The id stays in the tooltip. */
export const aiName = (id: string): string => {
  const base = id.replace(/[-_ ]?agent$/i, '');
  return `${capital(base === '' ? id : base)} AI`;
};

/** 'ask_card' is 'Ask card'. The raw id stays in the tooltip. */
export const stepText = (step: string): string => capital(words(step));

/** The line's label, or its id while the lines are loading or the line is unknown. */
export const lineLabel = (lines: readonly Line[] | undefined, id: string): string => lines?.find((line) => line.id === id)?.label ?? id;
