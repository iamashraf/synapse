/** Stable hooks for the demo's browser acceptance spec. Attributes only: nothing else depends on them. */
export const wallTestIds = {
  row: 'wall-row',
  rowStep: 'wall-row-step',
  error: 'wall-error',
  detailError: 'call-detail-error',
  rowState: 'wall-row-state',
  detail: 'call-detail',
  detailStep: 'call-detail-step',
  detailPathItem: 'call-detail-path-item',
  detailTurn: 'call-detail-turn',
  detailCut: 'call-detail-turn-cut',
  detailEnded: 'call-detail-ended',
  detailEndedReason: 'call-detail-ended-reason',
  detailRevoked: 'call-detail-live-revoked',
  story: 'story-board',
  storyGist: 'story-board-gist',
  storyStep: 'story-board-step',
} as const;
