import type { LineInfo } from './types';

/** Shown when GET /customer/lines fails. Mirrors LINES in synapse/customer/routes_table.py. */
export const FALLBACK_LINES: readonly LineInfo[] = [
  { key: 'main', label: 'Main line' },
  { key: 'lost_card', label: 'Lost or stolen card' },
  { key: 'product', label: 'Product questions' },
  { key: 'person', label: 'Talk to a person' },
  { key: 'chat_to_call', label: 'Chat, then call' },
];
