import type { ReactNode } from 'react';
import { messages } from '../messages';
import './Chrome.css';

/** The three main views of the editor. The screen holds it and mirrors it in the URL as ?view=. */
export type EditorView = 'editor' | 'changes' | 'versions';

/** The one bar above the stage: identity at the start, editing controls in the middle, publishing at the end. */
export function EditorBar({ start, children, end }: { readonly start: ReactNode; readonly children?: ReactNode; readonly end?: ReactNode }) {
  return (
    <div className="flows-bar" role="toolbar" aria-label={messages.editor.bar.label}>
      <div className="flows-bar-start">{start}</div>
      <div className="flows-bar-mid">{children}</div>
      <div className="flows-bar-end">{end}</div>
    </div>
  );
}
