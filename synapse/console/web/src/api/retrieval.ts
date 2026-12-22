import { endpoint } from './endpoints';
import type { RetrievalBody } from './types';
import { arrayOf, bool, field, nullable, num, object, str, type Infer } from './validate';

/** Answer search settings: kept out of schemas.ts and the endpoints table so the initial load does not carry them; only features/policies imports this. */
export const parseRetrievalSettings = object({
  topK: field('top_k', num),
  temperature: nullable(num),
  topP: field('top_p', nullable(num)),
  minScore: field('min_score', nullable(num)),
});
export const parseRetrievalList = object({
  items: arrayOf(object({ scope: str, settings: parseRetrievalSettings })),
  sampling: bool, // the model that answers accepts temperature and top-p; false: neither is offered
});
export const parseRetrievalSaved = object({ scope: str, settings: parseRetrievalSettings });

export type RetrievalItem = Infer<typeof parseRetrievalList>['items'][number];

export const retrieval = endpoint('retrieval', 'GET', '/api/retrieval/settings', parseRetrievalList);
export const saveRetrieval = endpoint<'/api/retrieval/settings/{scope}', RetrievalBody, ReturnType<typeof parseRetrievalSaved>>(
  'saveRetrieval', 'PUT', '/api/retrieval/settings/{scope}', parseRetrievalSaved,
);
