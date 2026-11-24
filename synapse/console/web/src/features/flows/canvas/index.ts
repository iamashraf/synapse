/** The only door to the canvas. Nothing outside this folder may import @xyflow/react. */
export { FlowCanvas, type CanvasIssue, type CanvasSelection, type FlowCanvasProps } from './FlowCanvas';
export { FlowReadOnly, VersionData } from './FlowReadOnly';
export type { DiffMark, DiffMarks, PathStep } from './model';
export { autoLayout, COLUMN_GAP, edgeIds, kindOf, NODE_H, NODE_W } from './model';
export type { Attachment, Bundle, FlowLayoutResult } from './model';
export { attachmentsOf, bundlesOf, FOLD_WIDTH, layoutFlow, returnEdges, summaryOf } from './model';
export { chipText, sceneOf, type Box, type PlacedAttachment, type Route, type Scene, type Stub } from './routes';
