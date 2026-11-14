/** The only door to the canvas. Nothing outside this folder may import @xyflow/react. */
export { FlowCanvas, type CanvasIssue, type CanvasSelection, type FlowCanvasProps } from './FlowCanvas';
export { FlowReadOnly, VersionData } from './FlowReadOnly';
export type { PathStep } from './model';
export { autoLayout, COLUMN_GAP, edgeIds, kindOf, NODE_H, NODE_W } from './model';
